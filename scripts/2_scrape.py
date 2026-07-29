"""2단계 — Apify 로 인스타 스크래핑 (1패스: 국내 51팀 / 2패스: 멘션 후보)

Apify Actor `apify/instagram-scraper` 의 input 필드 (Store > Input 탭 확인, 2026-07):

    directUrls          프로필 URL 배열. `search` 와 동시 사용 불가 (URL 우선)
    resultsType         "posts"
    resultsLimit        1~50, **URL 당**
    onlyPostsNewerThan  "2026-06-29" 또는 "1 month"
    addParentData       true → 프로필(bio) 정보가 같이 온다 (2패스 후보 추출에 필요)

과금은 **결과 건수** 기준이고 무료 플랜은 $2.70 / 1,000건이다.
(SPEC 초안의 $1.50 은 Scale/Business 플랜 가격이라 실제보다 낮게 잡혀 있었다.)
따라서 로컬에서 날짜를 자르는 건 이미 돈을 낸 뒤 버리는 것 — 의미가 없다.
`onlyPostsNewerThan` 으로 **서버에서** 먼저 자르는 게 곧 비용 절감이다.

    python scripts/2_scrape.py --limit 3        # 예상 비용만 출력 (실행 안 함)
    python scripts/2_scrape.py --limit 3 --yes  # 3팀만 실제 실행 (동작 확인용)
    python scripts/2_scrape.py --yes            # 1패스 전체
    python scripts/2_scrape.py --pass2 --yes    # 2패스 (멘션 후보)

산출물: data/scraped.json, data/candidates.json (+ 이미지는 data/cache/img/)
        → 이어서 `python scripts/3_classify.py --instagram`
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    CACHE, DATA, domestic_artists, download_image, has_keyword,
    load_artists, read_json, require_env, write_json,
)

ACTOR = "apify~instagram-scraper"
API = "https://api.apify.com/v2"
PRICE_PER_1K = 2.70  # 무료 플랜 기준. 유료 플랜은 $2.30 ~ $1.50

MENTION_RE = re.compile(r"@([A-Za-z0-9._]{2,30})")

# 후보에서 걸러낼 계정 — 페스티벌/공연장/대형 매체 등 소속사가 아닌 것들
CANDIDATE_STOPLIST = {
    "instagram", "explore", "pentaport_festival", "pentaportrockfestival",
    "melon", "genie_music", "bugs_official", "spotify", "applemusic",
    "youtube", "naver", "kakao",
}


# ---------------------------------------------------------------- Apify

def run_actor(token: str, payload: dict, label: str, timeout: int = 900) -> list:
    """Actor 를 비동기로 돌리고 폴링해서 dataset 을 가져온다.

    run-sync 엔드포인트는 5분 제한이 있어 프로필 수십 개를 한 번에 못 돈다.
    """
    res = requests.post(
        f"{API}/acts/{ACTOR}/runs",
        params={"token": token},
        json=payload,
        timeout=60,
    )
    if res.status_code >= 400:
        raise SystemExit(f"[Apify 실행 실패 {res.status_code}] {res.text[:400]}")
    run = res.json()["data"]
    run_id, dataset_id = run["id"], run["defaultDatasetId"]
    print(f"  [{label}] run {run_id} 시작")

    started = time.time()
    status = run["status"]
    while status in ("READY", "RUNNING"):
        if time.time() - started > timeout:
            raise SystemExit(f"[중단] run {run_id} 가 {timeout}초를 넘겼습니다. Apify 콘솔에서 확인하세요.")
        time.sleep(10)
        r = requests.get(f"{API}/actor-runs/{run_id}", params={"token": token}, timeout=30)
        r.raise_for_status()
        status = r.json()["data"]["status"]
        print(f"    ... {status} ({int(time.time() - started)}s)")

    if status != "SUCCEEDED":
        print(f"  [경고] run {run_id} 상태 {status} — 부분 결과만 가져옵니다.")

    items = requests.get(
        f"{API}/datasets/{dataset_id}/items",
        params={"token": token, "clean": "true", "format": "json"},
        timeout=120,
    )
    items.raise_for_status()
    return items.json()


def scrape_handles(token: str, handles: list, posts: int, since: str,
                   chunk: int, tag: str, force: bool) -> list:
    """핸들 목록을 청크로 나눠 스크래핑. 청크 결과는 캐시하고 재사용한다."""
    out = []
    chunks = [handles[i:i + chunk] for i in range(0, len(handles), chunk)]
    for i, group in enumerate(chunks, 1):
        cache_file = CACHE / "apify" / f"{tag}_{since}_{posts}_{i:02d}.json"
        if cache_file.exists() and not force:
            cached = read_json(cache_file, [])
            print(f"  [{i}/{len(chunks)}] 캐시 재사용 ({len(cached)}건) — {cache_file.name}")
            out.extend(cached)
            continue

        payload = {
            "directUrls": [f"https://www.instagram.com/{h}/" for h in group],
            "resultsType": "posts",
            "resultsLimit": posts,
            "onlyPostsNewerThan": since,
            "addParentData": True,
        }
        items = run_actor(token, payload, f"{i}/{len(chunks)}")
        print(f"  [{i}/{len(chunks)}] {len(group)}계정 → {len(items)}건")
        write_json(cache_file, items)
        out.extend(items)
    return out


# ---------------------------------------------------------------- 정리

def iso_date(value) -> str:
    if not value:
        return ""
    return str(value)[:10]


def post_images(item: dict) -> list:
    """대표 이미지 + 캐러셀 하위 이미지.

    국내 밴드 MD 공지는 대부분 캐러셀(여러 장)이고 가격·부스 위치가
    2번째, 3번째 장에 있는 경우가 흔하다. displayUrl 한 장만 보면 놓친다.
    """
    urls, seen = [], set()

    def push(u):
        if u and isinstance(u, str) and u.startswith("http") and u not in seen:
            seen.add(u)
            urls.append(u)

    push(item.get("displayUrl"))
    for child in (item.get("childPosts") or []):
        if isinstance(child, dict):
            push(child.get("displayUrl"))
    for u in (item.get("images") or []):
        push(u)
    for u in (item.get("carouselImages") or []):
        push(u if isinstance(u, str) else (u or {}).get("url"))
    return urls


def find_biography(item: dict) -> str:
    """addParentData 로 딸려온 프로필 bio. 버전마다 위치가 달라 얕게 훑는다."""
    for key in ("biography", "ownerBiography"):
        if isinstance(item.get(key), str):
            return item[key]
    for key in ("owner", "user", "parentData", "profile"):
        sub = item.get(key)
        if isinstance(sub, dict) and isinstance(sub.get("biography"), str):
            return sub["biography"]
    return ""


def normalize(item: dict, artists: list, via: str, cutoff: datetime,
              allow_short: bool) -> dict | None:
    """Apify raw item → 우리 스키마. 필터에 걸리면 None."""
    ts = item.get("timestamp") or ""
    try:
        when = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        when = None
    if when and when < cutoff:
        return None  # 서버 필터를 못 믿을 때 대비한 2차 방어선

    caption = (item.get("caption") or "").strip()
    hit, reason = False, ""
    if has_keyword(caption):
        hit, reason = True, "keyword"
    elif allow_short and len(caption) < 30:
        # 캡션이 "MD 나왔어요🔥" 수준이거나 아예 비어 있고
        # 정보가 전부 이미지 안에 있는 케이스 (SPEC 6-1). vision 으로 넘긴다.
        hit, reason = True, "short_caption"

    mentions = list(item.get("mentions") or [])
    for u in (item.get("taggedUsers") or []):
        if isinstance(u, dict) and u.get("username"):
            mentions.append(u["username"])
    mentions += MENTION_RE.findall(caption)
    mentions += MENTION_RE.findall(find_biography(item))

    return {
        "ig": item.get("ownerUsername") or "",
        "via": via,
        "artists": artists,
        "shortcode": item.get("shortCode") or "",
        "url": item.get("url") or "",
        "timestamp": ts,
        "date": iso_date(ts),
        "caption": caption,
        "hit": hit,
        "hit_reason": reason,
        "mentions": sorted({m.lower() for m in mentions if m}),
        "image_urls": post_images(item) if hit else [],
        "image_files": [],
    }


def cache_post_images(posts: list, per_post: int) -> None:
    session = requests.Session()
    total = 0
    for p in posts:
        files = []
        for i, url in enumerate(p["image_urls"][:per_post]):
            dest = CACHE / "img" / f"{p['shortcode'] or p['ig']}_{i}.jpg"
            saved = download_image(url, dest, session)
            if saved:
                files.append(str(saved.relative_to(DATA.parent)).replace("\\", "/"))
        p["image_files"] = files
        total += len(files)
    print(f"  이미지 {total}장 캐시 (data/cache/img/)")
    print("  ↳ 인스타 CDN 링크는 며칠 뒤 만료되지만, 바이트로 받아 뒀으므로")
    print("    3단계 분류는 나중에 몇 번이든 다시 돌릴 수 있습니다.")


# ---------------------------------------------------------------- 2패스 후보

def build_candidates(posts: list, known: set, cap: int) -> list:
    """MD 관련 게시물의 @멘션에서 소속사/레이블 계정 후보를 뽑는다.

    51팀 소속사를 사전 조사하는 건 인디씬 특성상 틀릴 위험이 크다.
    추측 대신 실제 태그를 근거로 삼는다 (SPEC 6-3).
    """
    bucket: dict = {}
    for p in posts:
        if not p["hit"]:
            continue
        for m in p["mentions"]:
            if m in known or m in CANDIDATE_STOPLIST or len(m) < 3:
                continue
            slot = bucket.setdefault(m, {"ig": m, "count": 0, "referrers": []})
            slot["count"] += 1
            for a in p["artists"]:
                if a not in slot["referrers"]:
                    slot["referrers"].append(a)

    ranked = sorted(bucket.values(), key=lambda c: -c["count"])
    if len(ranked) > cap:
        print(f"  [주의] 후보 {len(ranked)}개 중 상위 {cap}개만 남깁니다 "
              f"(--max-candidates 로 조정). 잘린 후보: "
              + ", ".join(c["ig"] for c in ranked[cap:cap + 10])
              + (" ..." if len(ranked) > cap + 10 else ""))
    return ranked[:cap]


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--posts", type=int, default=15, help="계정당 게시물 수 (1~50, 기본 15)")
    ap.add_argument("--days", type=int, default=30, help="최근 N일 (기본 30)")
    ap.add_argument("--chunk", type=int, default=12, help="한 run 당 계정 수 (기본 12)")
    ap.add_argument("--limit", type=int, default=0, help="앞 N팀만 (동작 확인용)")
    ap.add_argument("--images", type=int, default=4, help="게시물당 캐시할 이미지 수 (기본 4)")
    ap.add_argument("--pass2", action="store_true", help="멘션 후보 2패스")
    ap.add_argument("--max-candidates", type=int, default=20, help="2패스 후보 상한 (기본 20)")
    ap.add_argument("--no-short", action="store_true",
                    help="캡션이 짧은 게시물을 vision 대상에서 제외 (비용 절약, 누락 위험)")
    ap.add_argument("--force", action="store_true", help="캐시 무시하고 다시 스크래핑 (돈 나감)")
    ap.add_argument("--yes", action="store_true", help="비용 확인 후 실제 실행")
    args = ap.parse_args()

    token = require_env("APIFY_TOKEN")
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    since = cutoff.date().isoformat()

    artists = domestic_artists()
    by_handle = {a["ig"].lower(): a for a in artists}
    known = set(a["ig"].lower() for a in load_artists()["artists"] if a.get("ig"))

    previous = read_json(DATA / "scraped.json", {"posts": []})

    if args.pass2:
        cand = read_json(DATA / "candidates.json", {"candidates": []})["candidates"]
        already = {p["ig"].lower() for p in previous["posts"]}
        targets = [c for c in cand if c["ig"] not in already]
        handles = [c["ig"] for c in targets]
        tag = "pass2"
        if not handles:
            raise SystemExit("2패스 대상이 없습니다. 먼저 1패스를 돌리세요.")
    else:
        targets = artists[: args.limit] if args.limit else artists
        handles = [a["ig"] for a in targets]
        tag = "pass1"

    est = len(handles) * args.posts
    cost = est * PRICE_PER_1K / 1000
    print(f"\n{'2패스 (멘션 후보)' if args.pass2 else '1패스 (국내 밴드)'}")
    print(f"  계정 {len(handles)}개 × 최대 {args.posts}건 = 최대 {est:,}건")
    print(f"  예상 비용  최대 ${cost:.2f}  (무료 플랜 ${PRICE_PER_1K}/1,000건)")
    print(f"  기간 필터  {since} 이후 — 실제 건수는 이보다 적게 나옵니다")
    if not args.yes:
        print("\n실제로 돌리려면 --yes 를 붙이세요. (--limit 3 --yes 로 먼저 테스트 권장)")
        return

    raw = scrape_handles(token, handles, args.posts, since, args.chunk, tag, args.force)
    print(f"\n수집 {len(raw)}건")

    posts = []
    for item in raw:
        owner = (item.get("ownerUsername") or "").lower()
        if args.pass2:
            cand = next((c for c in targets if c["ig"] == owner), None)
            linked = cand["referrers"] if cand else []
            via = "mention"
        else:
            a = by_handle.get(owner)
            linked = [{"ko": a["ko"], "ig": a["ig"], "day": a["day"]}] if a else []
            via = "direct"
        if not linked:
            continue
        rec = normalize(item, linked, via, cutoff, not args.no_short)
        if rec:
            posts.append(rec)

    hits = [p for p in posts if p["hit"]]
    kw = sum(1 for p in hits if p["hit_reason"] == "keyword")
    print(f"기간 통과 {len(posts)}건 / 1차 필터 통과 {len(hits)}건 "
          f"(키워드 {kw} + 짧은캡션 {len(hits) - kw})")

    print("\n이미지 캐시")
    cache_post_images(hits, args.images)

    merged = {p["shortcode"] or p["url"]: p for p in previous["posts"]}
    merged.update({p["shortcode"] or p["url"]: p for p in posts})
    all_posts = sorted(merged.values(), key=lambda p: p["timestamp"], reverse=True)

    write_json(DATA / "scraped.json", {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "since": since,
        "posts": all_posts,
    })
    print(f"\n저장: data/scraped.json (누적 {len(all_posts)}건)")

    if not args.pass2:
        candidates = build_candidates(posts, known, args.max_candidates)
        write_json(DATA / "candidates.json", {
            "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "candidates": candidates,
        })
        print(f"저장: data/candidates.json ({len(candidates)}개 후보)")
        for c in candidates[:10]:
            who = ", ".join(a["ko"] for a in c["referrers"][:3])
            print(f"  @{c['ig']:<28} {c['count']}회  ← {who}")
        if candidates:
            print("\n2패스: python scripts/2_scrape.py --pass2 --yes")

    print("다음:  python scripts/3_classify.py --instagram")


if __name__ == "__main__":
    main()
