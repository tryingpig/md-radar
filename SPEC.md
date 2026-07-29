# SPEC — 펜타포트 MD 레이더

## 1. 목표

2026 인천펜타포트 락 페스티벌 출연 66팀 중 **현장에서 MD/굿즈를 파는 팀**을 찾아내
아티스트별로 정리해 보여준다. 원본 인스타 게시물로 링크를 건다.

- 기간: 2026-07-31(금) ~ 08-02(일)
- 장소: 송도달빛축제공원
- 수집 범위: MD + 굿즈/부스 소식 전반

## 2. 아키텍처

```
공식 공지 크롤링 ─┐
                  ├→ Claude 분류 ─→ official.json / posts.json ─→ index.html
Apify 인스타 ─────┘
```

기존 개인 파이프라인 관례를 따른다: **Python → JSON → GitHub Pages → GitHub Actions**

## 3. 핵심 설계 결정 (여기 이유가 다 있음)

### 3-1. 왜 인스타 공식 API를 안 쓰나
Instagram Graph API는 **본인이 소유·관리하는 계정만** 읽을 수 있다.
제3자의 공개 계정 게시물을 조회하는 API는 존재하지 않는다. 선택지는 스크래핑뿐이다.

### 3-2. 왜 직접 스크래핑을 안 하나
- 로그아웃 상태: 프로필 1~2개 후 로그인 월. 사실상 불가.
- 로그인 상태: **20~30개 계정에서 액션 블록.** 51팀을 못 돈다.
  블록은 수 시간~수일, 반복 시 계정 정지. IP에도 차단이 걸려
  같은 회선의 개인 인스타 사용까지 영향받을 수 있다.
- 버너 계정: 신규 계정이 대량 프로필을 도는 건 봇 신호 그 자체. 더 빨리 죽는다.
- **GitHub Actions IP는 데이터센터 대역이라 로그인 단계에서 거의 100% 차단.**

### 3-3. 그래서 Apify
Apify도 API가 아니라 **스크래핑 대행 서비스**다. 주거용 프록시를 돌려 차단을 회피한다.
지불하는 비용은 코드값이 아니라 프록시값.

- Actor: `apify/instagram-scraper`
- 가격: **$2.70 / 1,000 results (무료 플랜, 2026-07 기준)**
  — 유료 플랜은 Starter $2.30 / Scale·Business $1.90~$1.50
- 무료 플랜 월 $5 크레딧 ≈ 1,850건
- 51팀 × 15건 = 최대 765건 ≈ **$2.1**. 2패스 20계정까지 하면 ≈ $2.9

> 초안에는 $1.50/1,000 로 적혀 있었으나 그건 Scale/Business 플랜 가격이다.
> 무료 플랜 기준으로는 예산 여유가 생각보다 없다 —
> 재시도 여지를 남기려면 `onlyPostsNewerThan` 으로 **서버단에서** 잘라야 한다.
> 로컬 날짜 필터는 이미 돈을 낸 결과를 버리는 것이라 비용 절감 효과가 0이다.

**부수 효과:** 인스타에 직접 붙는 주체가 Apify 서버이므로
**GitHub Actions에서 그대로 돌릴 수 있다.**

### 3-4. 펜타포트 사이트는 직접 크롤링
imweb 기반이라 방어가 거의 없다. 한국 가정용 IP + 평범한 헤더면 통과한다.
**단, 데이터센터 IP(GitHub Actions, 클라우드 fetcher)는 봇 탐지에 걸린다.**
→ 1단계는 로컬 전용이고, 산출물 `data/official.json` 을 커밋해 Actions로 넘긴다.

## 4. Apify Actor input (Store > Input 탭 확인, 2026-07)

| 필드 | 값 | 비고 |
|---|---|---|
| `directUrls` | 프로필 URL 배열 | `search` 와 동시 사용 불가 (URL 우선) |
| `resultsType` | `"posts"` | |
| `resultsLimit` | 1~50 | **URL 당** |
| `onlyPostsNewerThan` | `"2026-06-29"` 또는 `"1 month"` | 서버단 필터 = 비용 절감 |
| `addParentData` | `true` | 프로필 bio 가 같이 온다 → 2패스 후보 추출에 필요 |

출력에서 쓰는 필드: `caption`, `timestamp`, `url`, `shortCode`, `ownerUsername`,
`mentions`, `taggedUsers`, `displayUrl`, **`childPosts[].displayUrl`**.

> `childPosts` 가 중요하다. 국내 밴드 MD 공지는 대부분 캐러셀이고
> 가격·부스 위치가 2~3번째 장에 있는 경우가 흔하다. `displayUrl` 한 장만 보면 놓친다.

## 5. 데이터 스키마

### `data/artists.json` — 완료
```json
{ "ko": "실리카겔", "en": "Silica Gel", "ig": "silicagel.official",
  "day": "sun", "intl": false }
```
- `day`: `fri` | `sat` | `sun` — 각 22팀씩
- `intl`: 해외팀 여부. **국내 51 / 해외 15**
- `day_inferred: true` — 요일이 역산 추정인 항목 (4팀)

### `data/posts.json` — 3단계 산출물
```json
{ "artist_ko": "실리카겔", "artist_ig": "silicagel.official", "day": "sun",
  "ig": "msbsound", "via": "mention", "source": "instagram",
  "url": "https://www.instagram.com/p/XXXX/", "shortcode": "XXXX", "date": "2026-07-28",
  "type": "md", "title": "펜타포트 한정 티셔츠", "booth": "MD존 A-3",
  "price": "35,000원", "sale_date": "", "note": "선착순 200장",
  "pentaport": true, "confidence": "high", "evidence": "image", "caption": "..." }
```
- `type`: `md` | `goods` | `booth` | `notice`
- `source`: `instagram` | `official` / `via`: `direct` | `mention` | `official`

**`artist_*` 는 필수다.** 초안 스키마에는 `ig` 만 있었는데, 2패스에서 잡히는
레이블 계정(`msbsound` 등)은 `ig` 값이 `artists.json` 어디에도 없어서
어느 팀 건지 되돌릴 방법이 사라진다. `caption`·`shortcode`·`confidence` 도
사후 검증을 위해 남긴다.

### `data/official.json`
`artists[]` (위와 같은 모양) + `venue[]` (아티스트 무관 MD존/벤더 부스).

## 6. 알려진 이슈 (중요)

### 6-1. 이미지 안의 텍스트 — 가장 큰 구멍
국내 밴드 MD 공지는 **포스터 이미지 1장 + 캡션은 "MD 나왔어요🔥" 수준**인 경우가 많다.
가격·부스 위치·판매 시간이 전부 이미지 안에 있다. Apify는 캡션 텍스트만 준다.

→ 이미지를 Claude vision 에 넘겨야 한다.
→ 그런데 Apify가 주는 이미지 URL은 인스타 CDN 서명 링크라 며칠 뒤 만료된다.

**해결: 2단계에서 이미지를 바이트로 로컬에 받아 둔다** (`data/cache/img/`, gitignore).
만료되는 건 URL이지 바이트가 아니므로, 2단계와 3단계를 분리해도 된다.
프롬프트를 고쳐가며 3단계를 몇 번을 다시 돌려도 재스크래핑 비용($)이 0이다.
(사이트에 재호스팅하지 않는다는 6-2와는 다른 얘기다 — 로컬 캐시는 표시용이 아니다.)

또한 **캡션이 30자 미만인 게시물은 키워드에 안 걸려도 vision 대상에 넣는다.**
정보가 이미지 안에만 있는 케이스가 바로 이 구간이라서다. `--no-short` 로 끌 수 있다.

### 6-2. 이미지 재호스팅 금지
CDN URL을 사이트에 직접 박으면 며칠 뒤 깨진다. 저작권 문제도 있다.
**표시는 반드시 인스타 공식 embed로 한다.** 사이트에 나가는 건 캡션·URL·타임스탬프뿐.

### 6-3. 소속사/레이블 계정
MD 공지가 밴드 계정이 아니라 레이블 계정에만 올라오는 경우가 있다.

51팀의 소속사를 사전 조사하는 건 검증 비용이 크고 인디씬 특성상 소속 이동이 잦아
**틀릴 위험이 크다.** 대신 **2패스 자동 발견**으로 처리한다:

1. 1패스: 밴드 51팀 스크래핑
2. MD 관련 게시물의 `@멘션` + `taggedUsers` + 프로필 bio 에서 후보 추출
3. 2패스: 그 후보들만 다시 스크래핑

추측이 아니라 실제 태그 기반이므로 정확하다. 추가 비용 수십 센트.

**후보는 언급 횟수 순으로 상한(기본 20개)을 두고, 잘린 후보는 로그에 남긴다.**
상한 없이 돌리면 비용이 예측 불가가 되고, 조용히 자르면 "다 훑었다"고 착각하게 된다.

(참고로 확인된 예: 매직스트로베리사운드 `@msbsound` — 실리카겔 소속)

### 6-4. 데이터 신뢰도
- `宋冬野(Song Dongye)` — 공식 공지에 인스타 핸들 표기 없음. 중국 아티스트, 웨이보 추정. **65/66**
- 요일 추정 4팀 (HANA / 양정훈 / CASUALLY CONNECTED / Eddie and the Bricks)
  → 금·토 22팀씩이 확정이라 나머지를 일요일로 역산. 공식 타임테이블로 검증 필요.

## 7. 우선순위 (시간이 없다면)

1. **공식 MD 공지 3건**이 최우선. 이미 발행돼 있고, 가장 정확하고, **비용이 0**이다.
   `PENTAPORT OFFICIAL MD SALES INFORMATION` / `LINEUP T-SHIRT & FINAL ON-SITE MD LIST` /
   `2026 INCHEON PENTAPORT VENDOR BOOTHS`
   → 여기에 아티스트별 부스 정보가 충실하면 인스타 파트는 대폭 축소 가능.
2. **프론트 먼저 세운다.** `artists.json` 만으로도 66팀 카드 + 금/토/일 탭이 나온다.
   인스타 데이터가 하나도 없어도 배포 가능한 사이트가 서 있는 상태를 먼저 확보한다.
3. 국내 51팀만 스크래핑. 해외 헤드라이너(매시브 어택·픽시즈·크루앙빈)는 개별 MD 부스를 거의 안 낸다.
4. 프론트는 단일 HTML. 과설계 금지. 빌드 스텝 없음.

## 8. 참고 URL

라인업 공지 (핸들 원본):
- 1차 `https://pentaport.co.kr/Notice/?bmode=view&idx=171191698`
- 2차 `https://pentaport.co.kr/Notice/?bmode=view&idx=171280074`
- 3차 `https://pentaport.co.kr/Notice/?bmode=view&idx=171638933`
- 최종 `https://pentaport.co.kr/Notice/?bmode=view&idx=172086627`
