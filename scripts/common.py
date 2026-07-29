"""공용 유틸 — 경로, .env, JSON, 키워드 필터, 이미지 캐시.

경로는 전부 이 파일 기준으로 잡는다. 어느 디렉터리에서 실행하든
산출물은 항상 <repo>/data/ 에 떨어진다.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CACHE = DATA / "cache"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# MD/굿즈 1차 필터.
# 한글은 부분일치로 충분하지만, 영문은 단어 경계를 안 잡으면
# "MD" 가 "Amsterdam" 같은 데 걸린다.
KEYWORDS_KO = [
    "굿즈", "머치", "부스", "팝업", "판매", "한정", "선착순", "예약판매",
    "티셔츠", "티셔츠", "키링", "스티커", "포스터", "앨범", "엘피", "LP반",
    "펜타포트", "현장구매", "현장판매", "판매처", "수령",
]
KEYWORDS_EN = [
    "MD", "MERCH", "MERCHANDISE", "GOODS", "BOOTH", "POPUP", "POP-UP",
    "TSHIRT", "T-SHIRT", "TEE", "VENDOR", "PENTAPORT", "LIMITED",
]
_EN_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(re.escape(k) for k in KEYWORDS_EN) + r")(?![A-Za-z])",
    re.IGNORECASE,
)


# ---------------------------------------------------------------- env

def load_env() -> None:
    """<repo>/.env 를 os.environ 에 올린다. 이미 있는 값은 건드리지 않는다."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def require_env(name: str) -> str:
    load_env()
    value = (os.environ.get(name) or "").strip()
    if not value or "xxxxxxxx" in value:
        raise SystemExit(
            f"[중단] {name} 이(가) 없습니다.\n"
            f"       .env.example 을 .env 로 복사한 뒤 값을 채우세요."
        )
    return value


# ---------------------------------------------------------------- json

def read_json(path: Path, default=None):
    if not Path(path).exists():
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def load_artists() -> dict:
    data = read_json(DATA / "artists.json")
    if not data:
        raise SystemExit("[중단] data/artists.json 이 없습니다.")
    return data


def domestic_artists() -> list:
    """국내(intl=false) + 인스타 핸들이 있는 팀."""
    return [a for a in load_artists()["artists"] if not a.get("intl") and a.get("ig")]


# ---------------------------------------------------------------- text

def clean_text(text: str) -> str:
    """공백 정리 + NFKC 정규화.

    펜타포트 공지 제목은 수학 볼드 유니코드로 쓰여 있다
    ("𝗢𝗙𝗙𝗜𝗖𝗜𝗔𝗟 𝗠𝗗 𝗦𝗔𝗟𝗘𝗦"). NFKC 를 안 걸면 "MD" 부분일치가
    전부 실패해서 정작 제일 중요한 공지를 놓친다.
    """
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def has_keyword(text: str) -> bool:
    if not text:
        return False
    if any(k in text for k in KEYWORDS_KO):
        return True
    return bool(_EN_RE.search(text))


def norm_name(name: str) -> str:
    """아티스트 이름 대조용 정규화 — 공백/기호 제거 + 대문자."""
    name = unicodedata.normalize("NFKC", name or "")
    return re.sub(r"[^0-9A-Za-z가-힣]", "", name).upper()


def slug(text: str) -> str:
    """파일명으로 쓸 수 있게."""
    return re.sub(r"[^0-9A-Za-z가-힣._-]", "_", text or "x")[:80]


# ---------------------------------------------------------------- images

def download_image(url: str, dest: Path, session: requests.Session | None = None) -> Path | None:
    """이미지를 로컬에 내려받는다.

    인스타 CDN URL 은 서명이 붙어 있어 며칠 뒤 만료된다.
    스크래핑 직후 바이트로 받아 두면 분류(3단계)를 며칠 뒤에,
    몇 번이든 다시 돌릴 수 있다 — 재스크래핑 비용($) 없이.
    """
    dest = Path(dest)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    sess = session or requests
    try:
        res = sess.get(url, headers={"User-Agent": UA}, timeout=30)
        res.raise_for_status()
        if len(res.content) < 1024:  # 깨진 응답
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(res.content)
        return dest
    except Exception as e:
        print(f"    [img fail] {e} <- {url[:70]}")
        return None


def media_type(path: Path) -> str:
    ext = Path(path).suffix.lower()
    return {
        ".png": "image/png",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }.get(ext, "image/jpeg")
