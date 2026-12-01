# 침수 위험 회피 보행 경로 — 백엔드

2026년 2학기 공개SW프로젝트 01분반 B조 백엔드 레포지토리입니다.

폭우 때 걷는 사람에게 **최단 경로와 침수 위험을 피하는 경로를 함께 보여 주는** 서비스입니다.
강남역 반경 1km 보행망의 25m 구간마다 과거 침수흔적·지하 구간·저지대와 실시간 강우로 침수 위험도를 계산하고,
위험한 구간을 "더 긴 길"처럼 계산해 돌아가는 경로를 찾습니다.

- 프론트엔드: [OSSP-2026-2-B-FE](https://github.com/OSSP-2026-2-B/OSSP-2026-2-B-FE) (React + 카카오 지도)
- 배포 서버: `https://ossp-flood-route-api.onrender.com` (15분 동안 요청이 없으면 잠들어 첫 요청에 약 1분)
- API 명세: [`docs/api.md`](docs/api.md) (v1.6)

## 기능

| 기능 | 설명 |
| --- | --- |
| 구간별 침수 위험도 | `Risk = 1 − Π(1 − s·X·g)` — 침수흔적(H)·지하 구간(U)·저지대(L)를 실시간 1시간 강우로 깨움. 등급 안전 < 0.3 ≤ 주의 < 0.6 ≤ 위험 < 0.8 ≤ 고위험 |
| 세 가지 경로 비교 | `비용 = 보행 시간 × (1 + α·Risk²)` 로 A* 탐색. 최단(α=0)·균형(α=2)·안전(α=4). 추가 시간, '위험' 구간 통과 거리, 누적 위험, 경로 대표 등급, 피할 수 없는 위험 거리 |
| 통행 제외 | 규칙 1: 도로 전면통제·땅꺼짐 지점 30m 안 / 규칙 2: 서울시 침수경보 기준(1시간 72mm 등) 충족 시 침수 요인이 있는 지하 구간 |
| 위험 근거 | 구간마다 이유 태그 (예: `침수흔적 3회 (2010·2011·2022)`, `지하보도`, `저지대 (주변보다 3m 이상 낮음)`), 경로 위 위험 구간을 곳 단위로 묶어 표시 |
| 경로 없음 안내 | 목적지가 통제로 막히면 갈 수 있는 가장 가까운 이재민 임시주거시설로 안내 |
| 실시간 강우 | 서울시 10분 강우(서초구청·강남구청 중 큰 값) → 방재 AWS 1시간 강우 → 초단기실황·직전 관측값 → 가정 50mm 순서로 정해 항상 값이 있음 (출처 표시). 평소 30분, 비가 오면 10분, 실시간 강우를 못 받으면 3분마다 갱신 |
| 시연 시나리오 | 강우(`rain_mm`)·도로 통제(`closures`)를 가정해 계산 (발표 날 비가 오지 않아도 시연 가능) |

## 구조

```
app/           FastAPI 앱 (main.py), 설정·기준값 한 곳 (config.py), API (api/routes.py·observations.py)
routing/       보행 그래프, 지점 → 교차점 연결(locate.py), A* 경로(astar.py), 비용·등급, 경로 응답(service.py),
               임시주거시설 안내(fallback.py)
risk/          위험도 공식(model.py), 통행 제외 규칙(exclusion.py), 위험도 캐시(cache.py), 위험 구역 묶음(areas.py),
               지도 레이어(layer.py)
collectors/    수집기 (서울시 강우·돌발, 기상청 초단기실황·방재 AWS·기상특보), 스케줄러, 샘플 응답(fixtures/)
preprocess/    전처리: 보행망·25m 분할·지하 구간·침수이력 → segments.gpkg, 5m DEM·저지대 L, 임시주거시설
experiments/   α 확정 실험, 평가 실험, 저지대 분석, 결과(results/)
data/          전처리 결과 segments.gpkg·shelters.csv (원본 데이터는 올리지 않음)
docs/          API 명세·데이터·위험도 캐시·실험·저지대 문서
tests/         pytest (가상 지도 + 실제 강남역 보행망)
```

## 데이터 흐름

```
[전처리 — 한 번 실행하고 결과 파일만 커밋]
OSM 보행망 + 서울시 침수흔적도 ── python -m preprocess.build_segments ──▶ data/segments.gpkg (25m 구간 6,553개, U·H)
1:5000 수치지형도 ── python -m preprocess.dem5 ──▶ data/dem5.tif ── python -m preprocess.lowland ──▶ segments.gpkg 에 L 열
서울시 이재민임시주거시설 ── python -m preprocess.shelters ──▶ data/shelters.csv

[서버 — 실행 중]
스케줄러 (평소 30분 / 비 10분)
  └─ 수집기 (동시에): 서울시 10분 강우 · 방재 AWS 15분·1시간 강우 · 초단기실황 · 서울시 돌발(통제 지점)
       └─ risk.cache.build_risk_cache: 구간별 위험도 + 통행 제외 + 이유 태그 → 스냅샷
POST /api/route     출발·도착을 지상 교차점에 연결 → 모드별 A* → 비교 카드 값·위험 근거 (경로 없으면 임시주거시설)
GET  /api/risk-layer 화면 범위의 구간 위험 등급 (또는 등급별 면)
GET  /api/observations 강우 상태 바 (강우·특보·[확인]/[추정] 배지)
```

자세한 내용: 전처리 [`docs/data.md`](docs/data.md), 위험도 캐시·수집기 [`docs/risk_cache.md`](docs/risk_cache.md),
저지대 [`docs/lowland.md`](docs/lowland.md).

## 실행

```bash
conda env create -f environment.yml
conda activate flood_route
cp .env.example .env              # Windows: copy .env.example .env
uvicorn app.main:app --reload --port 8080
```

- API 문서(자동): http://localhost:8080/docs
- **API 키 없이 실행됩니다.** 기본값 `COLLECTOR_MODE=fixture` 는 `collectors/fixtures/` 의 녹화된 샘플 응답을 씁니다.
- 실제 데이터: `.env` 에 아래 키를 넣고 `COLLECTOR_MODE=live`.
- 시연만 할 때: `SCHEDULER_ENABLED=false` 로 켜고 요청에 `rain_mm` 을 주면 수집 없이 계산합니다.
- Docker: `docker build -t flood-route . && docker run -p 8080:8080 flood-route` (Render 배포와 같은 `Dockerfile`).

**API 키** (`.env` 에만 저장, 레포에 올리지 않음)

| 변수 | 발급처 | 쓰는 곳 |
| --- | --- | --- |
| `SEOUL_OPENDATA_KEY` | 서울 열린데이터광장 | 10분 강우량(`ListRainfallService`, 기본 강우), 실시간 돌발 정보(`AccInfo`, 통행 제외 규칙 1), 이재민임시주거시설(전처리) |
| `DATA_GO_KR_KEY` | 공공데이터포털 | 기상청 초단기실황 RN1 (서울시·방재 AWS 강우가 모두 없을 때 대체) |
| `KMA_APIHUB_KEY` | 기상청 API허브 | 방재 AWS 15분 강우(침수예보 조건)·1시간 강우(서울시 강우가 없을 때 2순위), 기상특보(강우 상태 바 배지) |
| `ITS_API_KEY` | 국가교통정보센터 | 지금은 쓰지 않음 (배포 서버 IP 차단으로 2026-11-17 서울시 돌발 정보로 대체, `collectors/its_control.py`) |
| `KAKAO_REST_KEY` | 카카오 개발자 | 쓰지 않음 (장소 검색은 FE 가 카카오 JS SDK 로 함) |

기준값(α, 위험도 파라미터, 등급 경계, 통행 제외 기준 등)은 모두 `app/config.py` 에 있고,
`.env` 에 같은 이름(대문자)으로 적으면 코드 수정 없이 바꿀 수 있습니다. 예) `ALPHA_BALANCED=3`

## API 요약

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| POST | `/api/route` | 출발·도착(시범 지역 안) → 모드별 경로 |
| GET | `/api/risk-layer` | `bbox` 범위의 구간별 위험 등급 (`shape=area` 면 등급별 면) |
| GET | `/api/observations` | 현재 강우, 기상특보, [확인]/[추정] 배지 |
| GET | `/health` | 서버 상태 |

```json
POST /api/route
{
  "start": { "lat": 37.5043, "lng": 127.0248 },
  "end":   { "lat": 37.4962, "lng": 127.033 },
  "modes": ["shortest", "balanced", "safety"],
  "rain_mm": 60
}
```

응답의 `routes[]` 마다 `distance_m`·`duration_min`·`detour_min`, `danger_length_m`('위험' 이상 통과 거리)·
`caution_length_m`·`risk_cost`(Σ 위험도×길이)·`route_grade`, 경로 선 `geometry`, 위험 근거 `danger_sections`.
최상위에 `unavoidable_danger_m`(어느 경로로 가도 지나야 하는 위험 거리), 지도용 `risk_areas`,
경로가 없을 때 `fallback`(임시주거시설). 좌표는 요청 `{lat, lng}`, 응답 GeoJSON `[경도, 위도]`.
시나리오 `rain_mm`(0~200)·`closures`(통제 지점, 최대 20)는 `/api/route` 본문과 `/api/risk-layer` 쿼리에 줄 수 있습니다.
전체 필드·오류 형식은 [`docs/api.md`](docs/api.md).

## 데이터

| 파일 | 내용 | 만드는 방법 |
| --- | --- | --- |
| `data/segments.gpkg` | 보행 구간 6,553개(25m 이하)·교차점 5,724개, EPSG:5186. 열: `U_flag`(지하), `H`·`H_count`·`H_years`(침수이력), `L`·`L_diff_m`(저지대) | `docs/data.md` 2장, `docs/lowland.md` 2장 |
| `data/shelters.csv` | 강남역 2km 안 이재민 임시주거시설 20곳 (보행 그래프 안 7곳) | `docs/data.md` 6장 |

원본(침수흔적도 SHP, OSM graphml, 수치지형도, DEM)은 용량·라이선스 때문에 올리지 않고 받는 방법만 문서에 적습니다.

## 실험 결과

자세한 표·그림은 [`docs/experiments.md`](docs/experiments.md), [`docs/lowland.md`](docs/lowland.md).

- **α 확정** (60mm, 150쌍): 균형 α=2 는 평균 5.1% 더 걷고 '위험' 구간 통과 거리 44.1% 감소 (상위 10% 추가 거리 14.3%,
  기준 20% 이내) → 균형 2, 안전 4.
- **강우 시나리오** (0~116mm, 150쌍): 50mm 에서 균형 경로가 평균 **1.2분(65m)** 더 걸어 '위험' 통과 거리 **−44%**,
  누적 위험 **−29%**. 30mm 이하는 위험도 0. 2022년 수준(100mm 이상)에서는 최단 경로 위험의 **68% 가 피할 수 없는 위험**
  → 피할 수 없는 위험 거리·임시주거시설 안내가 필요한 이유. 모든 강우에서 150쌍 모두 경로 있음.
- **민감도** (파라미터 하나씩 ±20%): 지하(U)는 경로를 거의 바꾸지 않고(4% 이하), 침수흔적 강도(H s)가 11~21%,
  저지대(L)는 72mm 이상에서 최대 34%. 시연 강우 60mm 는 H 의 a·b 에 영향받지 않음.
- **저지대(L)**: 침수흔적 구간의 98.7% 가 주변보다 1.5m 이상 낮고, 2010~2019 기록이 없던 곳의 2022년 새 침수는
  저지대 50.7% vs 그 외 10.4%. 위험도에는 1시간 55mm(침수예보 강우 조건)부터 100mm 까지 반영.

## 테스트

```bash
ruff check .
pytest -q
```

테스트는 샘플 응답(fixture)과 레포의 `data/segments.gpkg` 만 써서 키·네트워크 없이 돕니다 (CI: GitHub Actions).
`tests/test_lowland_service.py` 는 발표 시연 경로(신논현역 5번 출구 → 역삼초 40·60mm, 강남역 → 서초초 60mm)의 값을 고정합니다.

## 출처와 라이선스

- **코드**: MIT License ([`LICENSE`](LICENSE)).
- **보행망**: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors. `data/segments.gpkg` 는 OSM 에서 만든
  파생 데이터베이스로 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) 을 따릅니다 (출처 표기, 파생 데이터도 ODbL).
- **공공 데이터**: 서울시 침수흔적도, 서울시 강우량·실시간 돌발 정보·이재민임시주거시설, 기상청 초단기실황·방재 AWS·기상특보,
  국토지리정보원 1:5000 수치지형도·공개DEM. 출처와 이용 조건은 [`docs/data.md`](docs/data.md) 7장.

## 문서

| 문서 | 내용 |
| --- | --- |
| [`docs/api.md`](docs/api.md) | API 명세 (요청·응답 필드, 오류, 시나리오, 변경 기록) |
| [`docs/data.md`](docs/data.md) | 전처리 실행, `segments.gpkg`·`shelters.csv` 형식, 계산 규칙, 데이터 출처와 라이선스 |
| [`docs/risk_cache.md`](docs/risk_cache.md) | 위험도 캐시·수집기·강우 지연 규칙, live 점검 결과 |
| [`docs/experiments.md`](docs/experiments.md) | α 확정·평가 실험 (강우 시나리오, 민감도) |
| [`docs/lowland.md`](docs/lowland.md) | 저지대(L) 5m DEM 분석과 서비스 반영 |
