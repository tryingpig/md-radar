"""3단계 — Claude 로 MD 정보 구조화 (캡션 + 이미지)

왜 vision 이 필요한가: 국내 밴드 MD 공지는 포스터 이미지 1장 + 캡션은
"MD 나왔어요🔥" 수준인 경우가 많다. 가격·부스 위치·판매 시간이 전부
이미지 안에 있다 (SPEC 6-1).

2단계가 이미지를 **바이트로** 로컬에 받아 두므로 이 단계는 오프라인이고,
인스타 CDN 서명 링크 만료와 무관하다. 프롬프트를 고쳐가며 몇 번을 다시
돌려도 재스크래핑 비용($)이 들지 않는다.

    python scripts/3_classify.py --official     # 공식 공지 → data/official.json
    python scripts/3_classify.py --instagram    # 인스타      → data/posts.json
    python scripts/3_classify.py                # 둘 다 (입력이 있는 것만)

결과는 항목별로 캐시된다(data/cache/classify/). --force 로 재분류.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import anthropic

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    CACHE, DATA, load_env, load_artists, media_type, norm_name, read_json,
    slug, write_json,
)

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5")

RULES = """당신은 음악 페스티벌 MD(굿즈) 정보를 정리하는 도구다.

절대 규칙:
- 캡션과 이미지에 **실제로 쓰여 있는 것만** 추출한다.
- 추측·보완·일반화 금지. 모르는 항목은 빈 문자열("")로 둔다.
- 가격/부스/날짜는 원문 표기를 그대로 옮긴다 (예: "35,000원", "MD존 A-3").
- 이미지 안의 글자를 반드시 읽어라. 정보 대부분이 거기에 있다."""

POST_SCHEMA = {
    "type": "object",
    "properties": {
        "is_md": {"type": "boolean", "description": "이 게시물이 MD/굿즈/부스 판매 정보인가"},
        "type": {"type": "string", "enum": ["md", "goods", "booth", "notice", "none"]},
        "title": {"type": "string", "description": "품목명 또는 한 줄 요약. 없으면 \"\""},
        "booth": {"type": "string", "description": "부스 위치/판매처. 없으면 \"\""},
        "price": {"type": "string", "description": "가격 원문. 없으면 \"\""},
        "sale_date": {"type": "string", "description": "판매 일시 원문. 없으면 \"\""},
        "note": {"type": "string", "description": "수량/선착순/주의사항 등. 없으면 \"\""},
        "pentaport": {"type": "boolean", "description": "펜타포트 현장 판매와 관련된 내용인가"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "evidence": {"type": "string", "enum": ["caption", "image", "both", "none"]},
    },
    "required": ["is_md", "type", "title", "booth", "price", "sale_date",
                 "note", "pentaport", "confidence", "evidence"],
    "additionalProperties": False,
}

OFFICIAL_SCHEMA = {
    "type": "object",
    "properties": {
        "artists": {
            "type": "array",
            "description": "특정 아티스트에 귀속되는 MD/부스 정보",
            "items": {
                "type": "object",
                "properties": {
                    "artist": {"type": "string", "description": "공지에 적힌 아티스트 표기 그대로"},
                    "title": {"type": "string"},
                    "booth": {"type": "string"},
                    "price": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["artist", "title", "booth", "price", "note"],
                "additionalProperties": False,
            },
        },
        "venue": {
            "type": "array",
            "description": "아티스트와 무관한 공식 MD존/벤더 부스/운영 안내",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["md", "booth", "vendor", "notice"]},
                    "title": {"type": "string"},
                    "location": {"type": "string"},
                    "price": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["kind", "title", "location", "price", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["artists", "venue"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------- API

def image_block(path: Path) -> dict | None:
    p = Path(path)
    if not p.is_absolute():
        p = DATA.parent / p
    if not p.exists():
        return None
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type(p),
            "data": base64.standard_b64encode(p.read_bytes()).decode("ascii"),
        },
    }


def ask(client, blocks: list, schema: dict, effort: str, max_tokens: int) -> dict | None:
    resp = client.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=RULES,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": blocks}],
    )
    if resp.stop_reason == "refusal":
        print("    [거부] 안전 분류기가 요청을 거절했습니다. 건너뜁니다.")
        return None
    if resp.stop_reason == "max_tokens":
        print("    [경고] max_tokens 초과 — 결과가 잘렸을 수 있습니다.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    if not text:
        return None
    return json.loads(text)


def cached(key: str, force: bool):
    path = CACHE / "classify" / f"{slug(key)}.json"
    if path.exists() and not force:
        return read_json(path), path
    return None, path


# ---------------------------------------------------------------- 인스타

def classify_instagram(client, force: bool) -> None:
    src = read_json(DATA / "scraped.json")
    if not src:
        print("data/scraped.json 이 없습니다. 2단계를 먼저 돌리세요.")
        return

    hits = [p for p in src["posts"] if p.get("hit")]
    print(f"\n인스타 분류 대상 {len(hits)}건")

    out = []
    for i, post in enumerate(hits, 1):
        key = f"ig_{post['shortcode'] or post['ig']}"
        result, path = cached(key, force)
        tag = "캐시" if result else "분류"

        if not result:
            names = ", ".join(a["ko"] for a in post["artists"])
            blocks = []
            for f in post.get("image_files", [])[:3]:
                block = image_block(f)
                if block:
                    blocks.append(block)
            blocks.append({"type": "text", "text": (
                f"밴드: {names}\n"
                f"계정: @{post['ig']}\n"
                f"게시일: {post['date']}\n"
                f"캡션:\n{post['caption'][:1500] or '(없음)'}\n\n"
                "위 게시물이 MD/굿즈/부스 판매 정보인지 판단하고, 맞다면 항목을 추출하라.\n"
                "MD 와 무관한 공연 홍보·일상 게시물이면 is_md=false, type=\"none\" 으로 답하라."
            )})
            result = ask(client, blocks, POST_SCHEMA, "low", 8000)
            if result is None:
                continue
            write_json(path, result)

        mark = "MD" if result["is_md"] else "  "
        print(f"  [{i}/{len(hits)}] {tag} {mark} @{post['ig']:<26} {result['title'][:32]}")

        if not result["is_md"]:
            continue
        for a in post["artists"]:
            out.append({
                "artist_ko": a["ko"],
                "artist_ig": a["ig"],
                "day": a["day"],
                "ig": post["ig"],
                "via": post["via"],
                "source": "instagram",
                "url": post["url"],
                "shortcode": post["shortcode"],
                "date": post["date"],
                "type": result["type"],
                "title": result["title"],
                "booth": result["booth"],
                "price": result["price"],
                "sale_date": result["sale_date"],
                "note": result["note"],
                "pentaport": result["pentaport"],
                "confidence": result["confidence"],
                "evidence": result["evidence"],
                "caption": post["caption"][:300],
            })

    out.sort(key=lambda r: (r["day"], r["artist_ko"]))
    write_json(DATA / "posts.json", {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "posts": out,
    })
    print(f"저장: data/posts.json (MD 확인 {len(out)}건 / {len({r['artist_ko'] for r in out})}팀)")


# ---------------------------------------------------------------- 공식 공지

def match_artist(name: str, index: dict) -> dict | None:
    key = norm_name(name)
    if not key:
        return None
    if key in index:
        return index[key]
    # 부분일치 (공지 표기가 "실리카겔 (Silica Gel)" 처럼 섞여 있는 경우)
    for k, a in index.items():
        if len(k) >= 3 and (k in key or key in k):
            return a
    return None


def classify_official(client, force: bool) -> None:
    src = read_json(DATA / "official_raw.json")
    if not src:
        print("data/official_raw.json 이 없습니다. 1단계를 로컬에서 먼저 돌리세요.")
        return

    index = {}
    for a in load_artists()["artists"]:
        index[norm_name(a["ko"])] = a
        if a.get("en"):
            index.setdefault(norm_name(a["en"]), a)

    artist_rows, venue_rows, unmatched = [], [], []
    notices = src["notices"]
    print(f"\n공식 공지 분석 {len(notices)}건")

    for n in notices:
        files = n.get("image_files", [])
        groups = [files[i:i + 6] for i in range(0, len(files), 6)] or [[]]

        for gi, group in enumerate(groups):
            key = f"official_{n['idx']}_{gi}"
            result, path = cached(key, force)
            tag = "캐시" if result else "분석"

            if not result:
                blocks = []
                for f in group:
                    block = image_block(f)
                    if block:
                        blocks.append(block)
                blocks.append({"type": "text", "text": (
                    f"펜타포트 공식 공지\n"
                    f"제목: {n['title']}\n\n"
                    f"본문:\n{(n.get('text') or '')[:6000] or '(본문 없음 — 이미지만)'}\n\n"
                    "이 공지에서 MD/굿즈/부스 정보를 추출하라.\n"
                    "- 특정 아티스트의 MD/부스는 artists 배열에 넣는다.\n"
                    "- 공식 MD존, 벤더 부스, 운영 안내처럼 아티스트와 무관한 건 venue 배열에 넣는다.\n"
                    "- 이미지가 표/리스트라면 행을 빠짐없이 옮겨라.\n"
                    "- 해당 정보가 전혀 없으면 두 배열 모두 빈 배열로 답하라."
                )})
                result = ask(client, blocks, OFFICIAL_SCHEMA, "medium", 16000)
                if result is None:
                    continue
                write_json(path, result)

            print(f"  {tag} {n['title'][:40]} [{gi + 1}/{len(groups)}] "
                  f"→ 아티스트 {len(result['artists'])} / 공용 {len(result['venue'])}")

            for row in result["artists"]:
                a = match_artist(row["artist"], index)
                if not a:
                    unmatched.append(row["artist"])
                    continue
                artist_rows.append({
                    "artist_ko": a["ko"],
                    "artist_ig": a.get("ig") or "",
                    "day": a["day"],
                    "ig": "",
                    "via": "official",
                    "source": "official",
                    "url": n["url"],
                    "shortcode": "",
                    "date": "",
                    "type": "booth" if row["booth"] else "md",
                    "title": row["title"],
                    "booth": row["booth"],
                    "price": row["price"],
                    "sale_date": "",
                    "note": row["note"],
                    "pentaport": True,
                    "confidence": "high",   # 공식 공지가 가장 정확한 출처
                    "evidence": "official",
                    "caption": "",
                })
            for row in result["venue"]:
                venue_rows.append({**row, "source": "official",
                                   "notice": n["title"], "url": n["url"]})

    if unmatched:
        uniq = sorted(set(unmatched))
        print(f"\n  [주의] artists.json 과 매칭 안 된 이름 {len(uniq)}개: "
              + ", ".join(uniq[:12]) + (" ..." if len(uniq) > 12 else ""))

    artist_rows.sort(key=lambda r: (r["day"], r["artist_ko"]))
    write_json(DATA / "official.json", {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "artists": artist_rows,
        "venue": venue_rows,
        "unmatched": sorted(set(unmatched)),
    })
    print(f"저장: data/official.json (아티스트 {len(artist_rows)} / 공용 {len(venue_rows)})")


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--official", action="store_true")
    ap.add_argument("--instagram", action="store_true")
    ap.add_argument("--force", action="store_true", help="캐시 무시하고 재분류")
    args = ap.parse_args()

    do_official = args.official or not args.instagram
    do_instagram = args.instagram or not args.official

    # 자격증명은 SDK 가 순서대로 찾는다:
    #   ANTHROPIC_API_KEY → ANTHROPIC_AUTH_TOKEN → `ant auth login` 프로필
    # 그래서 API 키를 강제하지 않는다. 프로필만 있어도 돈다.
    load_env()
    try:
        client = anthropic.Anthropic()
    except Exception as e:
        raise SystemExit(
            f"[중단] Anthropic 자격증명을 찾지 못했습니다 ({e}).\n"
            "  방법 1) ant auth login   — 지금 쓰는 클로드 계정 프로필 생성\n"
            "  방법 2) .env 에 ANTHROPIC_API_KEY=sk-ant-... 추가"
        )
    print(f"모델: {MODEL}")

    if do_official:
        classify_official(client, args.force)
    if do_instagram:
        classify_instagram(client, args.force)


if __name__ == "__main__":
    main()
