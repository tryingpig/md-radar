# 펜타포트 MD 레이더

2026 인천펜타포트 락 페스티벌(7/31~8/2) 출연 66팀 중 **현장에서 MD/굿즈를 파는 팀**을
찾아 금/토/일 탭으로 보여주는 단일 페이지. 원본 인스타 게시물로 링크를 건다.

설계 배경과 결정 사항은 **[SPEC.md](SPEC.md)** 를 먼저 읽을 것.

## 파이프라인

```
공식 공지 (로컬)  1_official.py ─┐
                                 ├→ 3_classify.py ─→ official.json ─┐
                                 │                                  ├→ index.html
Apify 인스타      2_scrape.py ───┴→ 3_classify.py ─→ posts.json ────┘
```

| 단계 | 파일 | 어디서 | 산출물 |
|---|---|---|---|
| 0 | `data/artists.json` | — | 66팀 / 핸들 65 (완료) |
| 1 | `scripts/1_official.py` | **로컬만** | `data/official_raw.json` + 이미지 캐시 |
| 2 | `scripts/2_scrape.py` | 로컬 또는 Actions | `data/scraped.json`, `data/candidates.json` |
| 3 | `scripts/3_classify.py` | 로컬 또는 Actions | `data/official.json`, `data/posts.json` |
| 4 | `index.html` | GitHub Pages | — |

1단계가 로컬 전용인 이유: imweb 은 방어가 약하지만 데이터센터 IP(Actions, 클라우드
fetcher)는 봇 탐지에 걸린다. 그래서 `data/official.json` 은 로컬에서 만들어 커밋한다.

## 실행

```bash
pip install -r requirements.txt
cp .env.example .env        # APIFY_TOKEN, ANTHROPIC_API_KEY 채우기

# 1. 공식 공지 (비용 0, 가장 정확한 출처 — 여기부터)
python scripts/1_official.py
python scripts/3_classify.py --official

# 2. 인스타 — 먼저 3팀으로 동작 확인
python scripts/2_scrape.py --limit 3           # 예상 비용만 출력
python scripts/2_scrape.py --limit 3 --yes     # 실제 실행
python scripts/3_classify.py --instagram

# 3. 전체
python scripts/2_scrape.py --yes
python scripts/2_scrape.py --pass2 --yes       # 멘션에서 발견된 소속사 계정
python scripts/3_classify.py --instagram

# 4. 확인
python -m http.server 8000                     # → http://localhost:8000
```

`--yes` 없이 실행하면 예상 비용만 출력하고 끝난다. 돈 나가는 유일한 단계라
안전장치를 뒀다.

## 비용

| 항목 | 단가 | 이 프로젝트 |
|---|---|---|
| Apify `apify/instagram-scraper` | **$2.70 / 1,000건** (무료 플랜) | 51계정 × 15건 ≈ **$2.1** |
| 2패스 (멘션 후보 20계정) | 동일 | ≈ $0.8 |
| Claude 분류 | 입력 $5 / 출력 $25 per 1M | 수십 건 수준, 무시 가능 |

무료 크레딧이 월 $5라 **여유가 거의 없다.** 그래서:

- `onlyPostsNewerThan` 으로 **서버에서** 먼저 자른다. 로컬 필터는 이미 돈을 낸 뒤 버리는 것이라 의미가 없다.
- 같은 조건의 재실행은 `data/cache/apify/` 캐시를 재사용한다 (`--force` 로 무시).
- 이미지는 바이트로 로컬에 받아 두므로 **3단계 재실행은 공짜다.** 분류 프롬프트를 몇 번을 고치든 재스크래핑이 없다.

> SPEC 초안에 적힌 $1.50/1,000 은 Scale/Business 플랜 가격이었다. 무료 플랜 실제 단가는 $2.70.

## GitHub Actions

`.github/workflows/scrape.yml` — **수동 실행(workflow_dispatch)만.** cron 을 안 건 이유는
파일 상단 주석에 있다(요약: 한 번에 $2, 무료 크레딧 $5, 대회는 4일 뒤 종료).

Secrets 두 개가 필요하다: `APIFY_TOKEN`, `ANTHROPIC_API_KEY`.

## 배포

Settings → Pages → Source: `main` / `/ (root)`. 빌드 없음, `index.html` 이 그대로 웹루트다.

## 데이터 스키마

`data/posts.json`
```json
{ "updated": "2026-07-29T...",
  "posts": [{
    "artist_ko": "실리카겔", "artist_ig": "silicagel.official", "day": "sun",
    "ig": "msbsound", "via": "mention", "source": "instagram",
    "url": "https://www.instagram.com/p/XXXX/", "shortcode": "XXXX", "date": "2026-07-28",
    "type": "md", "title": "펜타포트 한정 티셔츠", "booth": "MD존 A-3",
    "price": "35,000원", "sale_date": "", "note": "선착순 200장",
    "pentaport": true, "confidence": "high", "evidence": "image", "caption": "..."
  }] }
```

- `via`: `direct`(밴드 계정) / `mention`(소속사·레이블 계정) / `official`(공식 공지)
- `artist_*` 는 **필수**다. 2패스에서 잡힌 레이블 계정(`msbsound` 등)은 `ig` 만으로는
  `artists.json` 어디에도 매칭되지 않기 때문.

`data/official.json` 은 `artists[]`(위와 같은 모양) + `venue[]`(아티스트 무관 MD존/벤더 부스).

## 알려진 한계

- `宋冬野(Song Dongye)` — 공식 공지에 인스타 핸들 표기 없음(웨이보 추정). 핸들 65/66.
- 요일 추정 4팀 (HANA / 양정훈 / CASUALLY CONNECTED / Eddie and the Bricks) —
  금·토 22팀씩이 확정이라 나머지를 일요일로 역산. 공식 타임테이블로 검증 필요.
- 캡션이 비었거나 아주 짧은 게시물은 정보가 이미지 안에만 있을 수 있어 기본적으로
  vision 대상에 포함한다(`--no-short` 로 제외 가능, 비용은 줄지만 누락 위험).
- 이미지는 **재호스팅하지 않는다.** 표시는 인스타 공식 embed 로만 한다. CDN 링크를 직접
  박으면 며칠 뒤 전부 깨진다.
