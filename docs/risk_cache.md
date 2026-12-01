# 위험도 캐시와 수집기

팀 논의 3번(위험도 모듈 인터페이스)·4번(수집기 중 위험도 입력 담당분) 구현.

## 흐름

```
스케줄러 (collectors/scheduler.py, 평소 30분 / 강우 시 10분 / 실시간 강우를 못 받았거나 실패하면 3분)
  └─ risk.cache.update_risk_cache() -> int
       ├─ 네 수집기를 동시에 부른다 (한 번 호출 제한 5초, collector_timeout_s)
       │   ├─ collectors.seoul_rain   서울시 10분 강우 → 1h·3h         (1순위)
       │   ├─ collectors.aws_rain     방재 AWS RN-60m → 1h, RN-15m → 15m (2순위 1h · O_H 15분 조건)
       │   ├─ collectors.kma_ultra    초단기실황 RN1 → 1h               (3순위)
       │   └─ collectors.seoul_incident 서울시 돌발 전면통제·땅꺼짐 지점 (통행 제외 규칙 1)
       ├─ 강우를 정하는 순서 (아래) → 강우 값이 없는 경우는 없음
       └─ build_risk_cache(정적, 강우, 통제 지점) → 스냅샷 교체
API (app/api/routes.py)
  ├─ 시나리오 없음: risk.cache.ensure_snapshot()  스냅샷이 없거나(서버가 막 깨어남) 35분보다 오래됐으면
  │                그 자리에서 수집하고 기다림. 503 은 그래도 만들 수 없을 때만 (서버 오류)
  ├─ rain_mm 있음: risk.cache.build_scenario(rain_mm, closures)  (요청마다 계산, 캐시는 그대로, 503 검사 없음)
  ├─ closures 만:  503 검사 후 build_scenario(closures=..., base_rain=실시간 rain)
  ├─ POST /api/route       스냅샷의 risk·excluded·reasons·rain → routing.service.plan_routes
  └─ GET  /api/risk-layer  스냅샷 + risk.cache.get_static() 의 구간 모양 → risk.layer.build_layer
```

## 계산 함수 `build_risk_cache(static, rain, controls, now, scenario=False)`

정적 데이터 + 강우 + 통제 지점 → 스냅샷 (아래 모양). 수집기·캐시 상태를 모르는 순수 함수라
실서비스와 발표 시연이 **같은 계산 코드**를 지난다. 다른 것은 강우·통제 지점을 어디서 가져오는지뿐이다.

| | 실서비스 `RiskCache.update()` | 시연 `RiskCache.scenario(rain_mm, closures, base_rain)` |
| --- | --- | --- |
| 강우 | 수집기 (서울시 → 방재 AWS → 초단기실황·직전 값 → 가정, 아래 '강우를 정하는 순서') | `rain_mm` 이 있으면 `scenario_rain(rain_mm)`: 1h = rain_mm, 3h·15m = None, `source: "scenario"`. 없으면 `base_rain`(실시간 스냅샷의 rain) 그대로 |
| 통제 지점 | 서울시 돌발 정보 수집 (실패 시 직전 목록) | 마지막으로 수집한 실제 통제 + `closures`(종류 `시나리오` → 이유 태그 `도로 통제 (시나리오)`) |
| `scenario` | `False` | `True` |
| 결과 | 캐시 교체 → `get_snapshot()` | 돌려주기만 함 (캐시 그대로) |

- 안에서 하는 일: `risk.model.compute_risks`(위험도) → `risk.exclusion.rule1_excluded`(통제 종류별) ·
  `rule2_excluded`(침수경보 기준) → 이유 태그(정적 요인 → 도로 통제 → 침수경보 순).
- 3시간 강우를 모르면 규칙 2 는 1시간 72mm 조건만 본다 (초단기실황 대체 때와 같음).
  그래서 강우 입력이 같으면 초단기실황 대체 결과와 시나리오 결과가 같다 (테스트로 확인).
- 실제 강남역 데이터(통제 지점 1건)에서 강우 값 하나 계산에 약 30ms → API 요청마다 불러도 된다.

## 스냅샷 (`get_snapshot()`)

| 키 | 설명 |
| --- | --- |
| `risk` | `{segment_id: 위험도}`. 0 인 구간 생략 → `find_route(risk=...)` 에 그대로 |
| `excluded` | 통행 제외 `segment_id` 집합 (규칙 1 ∪ 규칙 2) → `find_route(excluded=...)` |
| `reasons` | `{segment_id: [이유 태그]}` — 위험도 > 0 또는 통행 제외 구간만. 예) `["침수흔적 2회 (2011·2022)", "도로 통제 (전면통제)"]` |
| `rain` | `rain_1h_mm`, `rain_3h_mm`(모르면 null), `rain_15m_mm`(모르면 null), `updated_at`(관측 시각, 가정·시나리오면 null), `delayed`, `source`(seoul/aws/kma/previous/assumed, 시나리오는 scenario), `source_label`(화면 문구), `assumed`(가정 강우면 true), `last_normal_at`(마지막 서울시 정상 관측) |
| `control_points` | 규칙 1 통제 지점 `[{lng, lat, kind, message}]` (시나리오면 `closures` 도 `kind: "시나리오"` 로 포함) |
| `computed_at` | 계산 시각 |
| `scenario` | 가정(`rain_mm`·`closures`)이 들어간 시연 계산이면 `true`. 실시간 스냅샷은 `false` |

첫 갱신 전에는 `None`. API 는 `get_snapshot()` 대신 `ensure_snapshot()` 을 읽는다: 스냅샷이 없거나
`snapshot_max_age_min`(35분)보다 오래됐으면 그 자리에서 수집해 돌려준다. 동시에 들어온 요청·스케줄러 갱신은
한 번만 수집하고 나머지는 그 결과를 기다린다. `SCHEDULER_ENABLED=false` 면 수집하지 않는다 (시나리오 전용 모드).

## 강우를 정하는 순서 (v1.6, 2026-12-01)

목표: **강우 값을 못 정하는 경우가 없게.** 예전에는 서울시 관측이 60분 넘게 끊기거나 서버가 막 깨어난 직후
503 `DATA_UNAVAILABLE` 이었다 (초단기실황 값이 있어도 503, 한 번 실패하면 다음 수집까지 30분).

| 순서 | 출처 | 쓰는 조건 | `source` | `delayed` |
| --- | --- | --- | --- | --- |
| 1 | 서울시 10분 강우 (서초구청·강남구청 중 큰 값) | 관측 20분 이내 | `seoul` | false |
| 2 | 방재 AWS `RN-60m` (강남 400·서초 401 중 큰 값) | 관측 20분 이내, 값이 있음 | `aws` | false |
| 3 | 초단기실황 RN1 / 직전 관측값 중 **관측 시각이 최근인 것** | 초단기실황 120분·직전 값 180분 이내 | `kma` / `previous` | true |
| 4 | 가정 강우 `rain_assumed_mm` = 50mm | 위가 모두 없음 | `assumed` | true |

- 1·2·3 은 서로 다른 기관(서울시 열린데이터광장, 기상청 API허브, 공공데이터포털)이라 함께 실패하는 일은 드물다.
  방재 AWS 는 이미 15분 강우 때문에 받던 응답의 `RN-60m` 열을 쓴다 (2026-12-01 live 확인, 관측 1~2분 전).
- 2·3·4 는 3시간 강우를 모른다 → 통행 제외 규칙 2 는 1시간 72mm 조건만 판단 (시나리오와 같음).
- 초단기실황은 정시 관측이 약 40분 뒤 올라와 관측 시각이 최대 약 100분 전이므로 한도를 120분으로 둔다.
- 4 의 50mm 는 침수흔적(H) 위험도가 최대가 되는 강우(`risk_h_b`) → 과거 침수 구간을 모두 '고위험'으로 보고 피한다.
  저지대(55mm부터)·지하 통행 제외(72mm)는 켜지지 않는다. 0mm 로 계산하면 위험한 길을 안전하다고 안내하므로
  (11-06 결정 '정적 요인만으로 R=0 계산 금지') 모를 때는 조심하는 쪽으로 둔다. 가정 값은 '직전 관측값'으로 다시 쓰지 않는다.
- 3·4 이면 다음 수집을 `collect_interval_retry_min`(3분) 뒤로 당긴다. 갱신 중 오류가 나도 3분 뒤 다시 시도한다.
  스케줄러 예약이 늦게 실행돼도 건너뛰지 않는다 (`misfire_grace_time=None`, 건너뛰면 다음 예약이 끊김).
- 수집기 안의 예상 못 한 오류도 그 출처의 실패로만 본다 (다른 출처로 넘어감).
- 방재 AWS 15분 값이 실패하거나 20분보다 오래되면 `null` (1시간 55mm 조건은 계속 동작).
- 통제 정보 수집 실패 시 직전 통제 목록을 유지 (통제 누락이 더 위험하므로).
- 화면: `/api/observations`·`/api/route` 의 `source_label` 을 그대로 쓰면 된다. 가정이면 `/api/observations` 의
  `rain_1h_mm`·`updated_at` 은 `null`(관측값처럼 보이지 않게), `/api/route` 의 `rain.rain_1h_mm` 은 계산에 쓴 50.

## 수집기 모드

`.env` 의 `COLLECTOR_MODE`

- `fixture` (기본): `collectors/fixtures/` 의 샘플 응답 사용. 키 없이 로컬 개발·테스트·CI.
  샘플의 관측 시각은 "지금"으로 옮겨서 돌려준다. 샘플 값: 1h 49.5mm / 3h 85.5mm / 15분 21.5mm /
  강남역 사거리 전면통제 1건. (`seoul_incident.xml`).
- `live`: 실제 API 호출. 키가 없으면 해당 수집기는 실패로 처리되어 위 강우를 정하는 순서를 따른다.

## live 점검 결과 (2026-11-11, `COLLECTOR_MODE=live`)

| 수집기 | 결과 | 조치 |
| --- | --- | --- |
| 서울시 `ListRainfallService` | 정상 응답. 구 필터 동작(서초구 11,979건·강남구 17,982건), 서초구청·강남구청 있음, 10분 간격(두 강우량계 모두 매시 9·19·…·59분). **필드 이름이 달랐음**: `RF_NM`·`RN_10M`·`DATA_CLCT_TM` (+ `RF_CD`·`GU_CD`·`GU_NM`) | `seoul_rain.py`·샘플 응답·테스트를 실제 필드 이름으로 수정 → 재점검에서 `source: seoul` 확인 |
| 초단기실황 | 정상 (격자 61·125, RN1 읽음) | 없음 |
| 방재 AWS (API허브 `nph-aws2_min`) | 처음엔 403(이 API 활용신청 전) → 신청 후 정상. `RN-15m` 열, 지점 `400`·`401` 있음(응답 지점 737개). 응답에 `#  RN-15m : 15분 누적 강수량 (mm)` 같은 설명 줄이 섞여 있음 | 열 이름 줄을 `YYMMDDHHMI`·`STN`·`RN-15m` 이 함께 있는 줄로 찾도록 보완 |
| ITS `eventInfo` | 정상. 범위 안 1건(공사). 실제 응답은 `eventDetailType`·`lanesBlocked` 가 비어 있고 `message` 가 `<공사>::도로::구간::…::부분통제::기관` 형식 | 판별은 `message` 단어(전면통제·땅꺼짐 등)에 의존. 실제 통제·땅꺼짐 사례가 나오면 문구 확인 |

- 서울시 1시간 강우는 강우량계마다 최근 60분 10분 값을 합한 뒤 서초구청·강남구청 중 큰 값을 쓴다
  (기획서 R(t)). 강우량계마다 따로 합하므로 두 강우량계의 수집 시각이 어긋나도 두 번 더해지지 않는다.
- 방재 AWS 가 실패하면 15분 강우는 `null` → O_H 의 15분 20mm 조건만 빠지고 1시간 55mm 조건은 동작한다.

## 통제 지점: ITS → 서울시 돌발 정보 (2026-11-17)

ITS `eventInfo` 는 해외 클라우드 서버 IP 를 막아 배포 서버(Render)와 AWS 서울 리전 모두에서 연결 시간 초과
(국가교통정보센터 Q&A: 서버 IP 별 방화벽 허용 신청 필요). 같은 역할을 서울시 실시간 돌발 정보(`AccInfo`)로 대신한다.

| 항목 | 서울시 `AccInfo` |
| --- | --- |
| 형식 | XML만 지원, 서울 전체 목록 (범위 조회 없음 → 받아서 시범 지역 사각형으로 거름) |
| 좌표 | `grs80tm_x`·`grs80tm_y` (EPSG:5181) → 경위도·EPSG:5186 으로 변환 |
| 전면통제 | `acc_info` 문장의 단어 (ITS 와 같은 단어 목록). 단, 공사(`acc_type` A04)는 차도 통제라 보도 통행이 가능하므로 제외 |
| 땅꺼짐 | 세부 유형 `acc_dtype` = `09B15`(도로침하) 또는 문장의 단어 |
| 키 | `SEOUL_OPENDATA_KEY` (강우와 같은 키) |

- 세부 유형에 `09B16`(도로침수)·`09B19`(강우통제) 도 있으나 규칙 1 범위 밖이라 쓰지 않는다 (필요하면 `classify` 에 추가).
- `collectors/its_control.py` 는 `ControlPoint`·`pilot_bbox`·단어 목록을 같이 쓰므로 남겨 둔다 (ITS 수집은 사용하지 않음).