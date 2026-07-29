"""1단계 — 펜타포트 공식 공지 수집 (링크 + 본문 + 이미지)

기존 1_pentaport_links.py / 1_pentaport_crawl.py 를 하나로 합친 것.
링크만 보고 싶으면 --list 를 쓴다.

**로컬 PC 에서 실행할 것.** imweb 은 방어가 약하지만 데이터센터 IP
(GitHub Actions, 클라우드 fetcher)는 봇 탐지에 걸린다. 한국 가정용 IP 권장.

    pip install -r requirements.txt
    python scripts/1_official.py            # 목록 + 본문 + 이미지
    python scripts/1_official.py --list     # 목록만 (본문 안 건드림)
    python scripts/1_official.py --browser  # 본문이 비면 Playwright 로 재시도

산출물: data/official_raw.json  (+ 이미지는 data/cache/official/)
        → 이어서 `python scripts/3_classify.py --official`
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CACHE, DATA, UA, clean_text, download_image, write_json  # noqa: E402

BASE = "https://pentaport.co.kr"
LIST_URL = f"{BASE}/Notice/"

KEYWORDS = [
    "MD", "머치", "굿즈", "GOODS", "MERCH",
    "BOOTH", "부스", "VENDOR", "벤더",
    "F&B", "TIMETABLE", "타임테이블", "T-SHIRT", "티셔츠",
]

HEADERS = {
    "User-Agent": UA,
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Referer": BASE,
}


def is_interesting(title: str) -> bool:
    upper = (title or "").upper()
    return any(k.upper() in upper for k in KEYWORDS)


def parse_list(html: str) -> dict:
    """목록 HTML 에서 {idx: title} 을 뽑는다."""
    soup = BeautifulSoup(html, "html.parser")
    found = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"idx=(\d+)", a["href"])
        if not m:
            continue
        title = clean_text(a.get_text())
        if len(title) < 3:
            continue
        idx = m.group(1)
        # 같은 idx 가 여러 번 나오면 더 긴 제목을 채택
        if idx not in found or len(title) > len(found[idx]):
            found[idx] = title
    return found


def trim_chrome(text: str, title: str) -> str:
    """전역 메뉴/푸터를 걷어낸다.

    imweb 본문 컨테이너 셀렉터가 안 잡히면 body 로 폴백하는데, 그러면
    사이트 내비게이션(2,000자 남짓)이 본문 앞에 통째로 붙는다.
    본문은 항상 '제목이 마지막으로 등장하는 지점' 뒤에서 시작하므로 거기서 자른다.
    """
    if not text or not title:
        return text
    pos = text.rfind(title)
    if pos > 0:
        text = text[pos + len(title):]
    for marker in ("\n목록\n", "\n이전글", "\n다음글", "\nPREV", "\nNEXT"):
        cut = text.find(marker)
        if cut > 200:
            text = text[:cut]
    return text.strip()


def extract_body(html: str, title: str = "") -> dict:
    """본문 텍스트 + 이미지 URL. imweb 은 컨테이너 클래스가 자주 바뀌어 넓게 잡는다."""
    soup = BeautifulSoup(html, "html.parser")
    node = (
        soup.select_one(".board_view_content")
        or soup.select_one(".bd_view_cont")
        or soup.select_one("#contents")
        or soup.select_one(".content")
        or soup.body
    )
    text = trim_chrome(clean_text(node.get_text("\n")), title) if node else ""

    images, seen = [], set()
    if node:
        # lazy-load 대비: src / data-src / data-original 전부 훑는다
        for img in node.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-lazy"):
                src = img.get(attr)
                if not src:
                    continue
                if src.startswith("//"):
                    src = "https:" + src
                url = urljoin(BASE, src)
                if url not in seen and not url.lower().endswith(".svg"):
                    seen.add(url)
                    images.append(url)
                break
        # 배경이미지로 넣는 경우도 있다
        for tag in node.find_all(style=True):
            for m in re.finditer(r"url\(['\"]?([^'\")]+)", tag["style"]):
                url = urljoin(BASE, m.group(1))
                if url not in seen and re.search(r"\.(jpg|jpeg|png|webp)", url, re.I):
                    seen.add(url)
                    images.append(url)

    return {"text": text, "images": images}


def fetch_requests(pages: int) -> tuple:
    session = requests.Session()
    notices = {}
    for page in range(1, pages + 1):
        url = LIST_URL if page == 1 else f"{LIST_URL}?page={page}"
        try:
            res = session.get(url, headers=HEADERS, timeout=20)
            res.raise_for_status()
            res.encoding = res.apparent_encoding or "utf-8"
        except Exception as e:
            print(f"  [목록 {page}p 실패] {e}")
            break
        found = parse_list(res.text)
        if not found:
            break
        before = len(notices)
        notices.update(found)
        print(f"  목록 {page}p — 누적 {len(notices)}건 (+{len(notices) - before})")
        if len(notices) == before:
            break
        time.sleep(1.0)
    return session, notices


def fetch_bodies(session: requests.Session, targets: list) -> list:
    results = []
    for t in targets:
        try:
            res = session.get(t["url"], headers=HEADERS, timeout=25)
            res.raise_for_status()
            res.encoding = res.apparent_encoding or "utf-8"
            body = extract_body(res.text, t["title"])
            results.append({**t, **body})
            print(f"  [OK] {t['title'][:44]} / 본문 {len(body['text'])}자 / 이미지 {len(body['images'])}장")
        except Exception as e:
            print(f"  [FAIL] {t['title'][:44]} -> {e}")
        time.sleep(1.5)  # 예의상 간격
    return results


def fetch_with_browser(targets: list) -> list:
    """JS 렌더링이 필요할 때. pip install playwright && playwright install chromium"""
    from playwright.sync_api import sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA, locale="ko-KR")
        for t in targets:
            try:
                page.goto(t["url"], wait_until="networkidle", timeout=40000)
                body = extract_body(page.content(), t["title"])
                results.append({**t, **body})
                print(f"  [OK] {t['title'][:44]} / 본문 {len(body['text'])}자 / 이미지 {len(body['images'])}장")
            except Exception as e:
                print(f"  [FAIL] {t['title'][:44]} -> {e}")
            time.sleep(1.0)
        browser.close()
    return results


MIN_CONTENT_BYTES = 40_000  # 이보다 작으면 로고/아이콘


def cache_images(notices: list) -> None:
    """공지 이미지를 로컬에 저장 — 3단계 vision 이 오프라인으로 돌 수 있게.

    본문 컨테이너를 못 잡으면 사이트 로고·SNS 아이콘까지 딸려 온다(한 공지당 10장 남짓).
    실제 포스터는 1~2MB, 크롬 이미지는 수 KB라 크기로 갈린다.
    안 거르면 vision 호출의 40%를 로고 읽는 데 쓴다.
    """
    session = requests.Session()
    for n in notices:
        files, chrome = [], 0
        for i, url in enumerate(n.get("images", [])[:40]):
            ext = re.search(r"\.(jpg|jpeg|png|webp|gif)", url, re.I)
            ext = ("." + ext.group(1).lower()) if ext else ".jpg"
            dest = CACHE / "official" / f"{n['idx']}_{i}{ext}"
            saved = download_image(url, dest, session)
            if not saved:
                continue
            if saved.stat().st_size < MIN_CONTENT_BYTES:
                saved.unlink(missing_ok=True)
                chrome += 1
                continue
            files.append(str(saved.relative_to(DATA.parent)).replace("\\", "/"))
        n["image_files"] = files
        if n.get("images"):
            print(f"  포스터 {len(files)}장 (로고 {chrome}장 제외) — {n['title'][:36]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="목록만 확인하고 끝낸다")
    ap.add_argument("--browser", action="store_true", help="Playwright 로 본문 렌더링")
    ap.add_argument("--pages", type=int, default=3, help="목록 페이지 수 (기본 3)")
    ap.add_argument("--all", action="store_true", help="MD 키워드 없는 공지도 전부 수집")
    args = ap.parse_args()

    print("펜타포트 공지 수집")
    session, notices = fetch_requests(args.pages)

    if not notices:
        print("\n공지를 하나도 못 찾음 → JS 렌더링이거나 IP 차단.")
        print("브라우저에서 직접 열어 확인:", LIST_URL)
        raise SystemExit(1)

    rows = [
        {
            "idx": idx,
            "title": title,
            "url": f"{BASE}/Notice/?bmode=view&idx={idx}",
            "md_related": is_interesting(title),
        }
        for idx, title in sorted(notices.items(), key=lambda x: -int(x[0]))
    ]

    print(f"\n총 {len(rows)}건:")
    for r in rows:
        print(f"  {'[MD]' if r['md_related'] else '    '} {r['title'][:58]}")

    targets = rows if args.all else [r for r in rows if r["md_related"]]
    print(f"\n본문 수집 대상 {len(targets)}건")

    if args.list:
        write_json(DATA / "official_links.json", rows)
        print("저장: data/official_links.json (목록만)")
        return

    bodies = fetch_with_browser(targets) if args.browser else fetch_bodies(session, targets)

    thin = [b for b in bodies if len(b["text"]) < 200]
    if thin and not args.browser:
        print(f"\n경고: {len(thin)}건의 본문이 200자 미만 → --browser 로 재시도해 보세요.")

    print("\n이미지 캐시")
    cache_images(bodies)

    write_json(
        DATA / "official_raw.json",
        {"source": LIST_URL, "notices": bodies, "all_titles": rows},
    )
    print(f"\n저장: data/official_raw.json ({len(bodies)}건)")
    print("다음: python scripts/3_classify.py --official")


if __name__ == "__main__":
    main()
