# API 명세 (v1.6)

침수 위험 회피 보행 경로 서비스 백엔드 API 입니다. 필드가 바뀌면 이 문서를 먼저 수정하고 FE 에 알립니다.


---

## 0. 공통

| 항목 | 내용 |
| --- | --- |
| Base URL (배포) | `https://ossp-flood-route-api.onrender.com` (15분 미사용 시 잠들고, 첫 요청에 약 1분 걸림) |
| Base URL (로컬) | `http://localhost:8080` |
| 서버 실행 | `uvicorn app.main:app --reload --port 8080` (레포 README 참고, API 키 없이 실행 가능) |
| 자동 문서 | `http://localhost:8080/docs` (서버 실행 중일 때) |
| 경로 | 모두 `/api` 로 시작 (`/health` 제외). axios baseURL 에는 `/api` 를 넣지 않습니다 |
| 형식 | 요청·응답 모두 JSON |
| 시간 | ISO 8601, 한국 시간 (`2026-11-13T15:50:00+09:00`) |
| 응답 시간 | 모든 API 는 10초(FE axios timeout) 안에 응답합니다 |
| 시범 지역 | 강남역 반경 1km. 출발·도착지는 이 안이어야 합니다 |
| 갱신 주기 | 위험도와 강우는 서버가 평소 30분, 비가 올 때 10분마다 갱신합니다 (실시간 강우를 못 받으면 3분) |
| 강우 출처 | 서울시 10분 강우 → 방재 AWS 1시간 강우 → 초단기실황·직전 관측값 → 가정 50mm 순서로 정해 **항상 값이 있습니다** (v1.6). 출처는 `source_label` |

**좌표 순서 (중요)**

| 위치 | 형식 | 예 |
| --- | --- | --- |
| 요청 (`start`, `end`, `closures`) | `{ "lat": 위도, "lng": 경도 }` | `{ "lat": 37.4979, "lng": 127.0276 }` |
| 응답 (경로 선, 위치, 지도 데이터) | GeoJSON 규칙 `[경도, 위도]` | `[127.0276, 37.4979]` |
| 쿼리 문자열 (`bbox`, `closures`) | `경도,위도` | `127.0276,37.4979` |

카카오맵에 그릴 때는 `[경도, 위도]` → `{ lat: 위도, lng: 경도 }` 로 바꿔야 합니다.

```js
// src/shared/api/axios.js 의 api 인스턴스 사용
const { data } = await api.post('/api/route', {
  start: { lat: 37.4979, lng: 127.0276 },
  end: { lat: 37.5045, lng: 127.0250 },
  modes: ['shortest', 'balanced'],
})

// 응답 좌표 → 카카오맵 좌표
const path = data.routes[0].geometry.coordinates.map(([lng, lat]) => ({ lat, lng }))
```

## 엔드포인트 요약

| 메서드 | 경로 | 화면 | 설명 |
| --- | --- | --- | --- |
| POST | `/api/route` | 경로 비교 화면 | 출발·도착지로 모드별 경로 계산 |
| GET | `/api/risk-layer` | 지도 | 화면 범위 안 구간별 위험 등급 (`shape=area` 면 등급별 면) |
| GET | `/api/observations` | 강우 상태 바 | 현재 강우, 특보, [확인]/[추정] 배지 |
| GET | `/health` | - | 서버 상태 확인. `{ "status": "ok" }` |

---

## 1. POST `/api/route`

출발지와 도착지를 받아 모드별 경로를 계산합니다.

### 요청

```json
{
  "start": { "lat": 37.4979, "lng": 127.0276 },
  "end": { "lat": 37.5045, "lng": 127.0250 },
  "modes": ["shortest", "balanced"]
}
```

| 필드 | 타입 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- | --- |
| `start` | `{lat, lng}` | O | | 출발 좌표 |
| `end` | `{lat, lng}` | O | | 도착 좌표 |
| `modes` | string[] | X | `["shortest", "balanced"]` | 계산할 경로 모드. 응답 `routes` 가 이 순서로 나옵니다 |
| `rain_mm` | number | X | 없음 | 발표 시연용 가정 강우 (0~200). [4. 시나리오](#4-시나리오-발표-시연용) 참고 |
| `closures` | `{lat, lng}`[] | X | `[]` | 발표 시연용 가정 통제 지점 (최대 20개). [4. 시나리오](#4-시나리오-발표-시연용) 참고 |

**경로 모드**

| 값 | 이름 | 설명 |
| --- | --- | --- |
| `shortest` | 최단 | 위험을 보지 않는 가장 짧은 경로 (화면의 "빠른 경로") |
| `balanced` | 균형 (기본) | 고위험 구간은 피하되 크게 돌아가지 않는 경로 (화면의 "안전 경로") |
| `safety` | 안전 우선 | 균형보다 위험을 더 피하는 경로. 더 많이 돌아갈 수 있음 |

통행 제외 구간(공식 도로 통제, 침수경보 기준 충족 시 지하 구간)은 모든 모드에서 지나가지 않습니다.

### 응답 200: 경로가 있을 때

```json
{
  "rain": { "rain_1h_mm": 48.0, "updated_at": "2026-11-13T15:50:00+09:00", "scenario": false,
            "source_label": "서울시 강우량계", "assumed": false },
  "routes": [
    {
      "mode": "shortest",
      "distance_m": 804,
      "duration_min": 15,
      "walk_speed_mps": 0.9,
      "detour_min": 0,
      "risk_segment_count": 3,
      "danger_length_m": 75,
      "caution_length_m": 120,
      "risk_cost": 182.4,
      "max_grade": "고위험",
      "route_grade": "주의",
      "geometry": {
        "type": "LineString",
        "coordinates": [[127.0276, 37.4979], [127.027531, 37.497866], [127.0250, 37.5045]]
      },
      "hazards": [
        {
          "segment_id": 1024,
          "grade": "고위험",
          "risk": 0.85,
          "location": [127.0265, 37.4998],
          "reasons": ["침수흔적 3회 (2010·2011·2022)"]
        }
      ],
      "danger_sections": [
        {
          "grade": "고위험",
          "length_m": 75,
          "segment_ids": [1023, 1024, 1025],
          "location": [127.0265, 37.4998],
          "reasons": ["침수흔적 3회 (2010·2011·2022)"]
        }
      ],
      "danger_section_count": 1
    },
    {
      "mode": "balanced",
      "distance_m": 896,
      "duration_min": 17,
      "walk_speed_mps": 0.9,
      "detour_min": 2,
      "risk_segment_count": 0,
      "danger_length_m": 0,
      "caution_length_m": 60,
      "risk_cost": 41.0,
      "max_grade": "주의",
      "route_grade": "안전",
      "geometry": {
        "type": "LineString",
        "coordinates": [[127.0276, 37.4979], [127.0281, 37.5003], [127.0250, 37.5045]]
      },
      "hazards": [],
      "danger_sections": [],
      "danger_section_count": 0
    }
  ],
  "unavoidable_danger_m": 0,
  "risk_areas": {
    "type": "FeatureCollection",
    "features": [
      {
        "type": "Feature",
        "geometry": {
          "type": "Polygon",
          "coordinates": [[[127.0262, 37.4996], [127.0268, 37.4996], [127.0268, 37.5001], [127.0262, 37.4996]]]
        },
        "properties": {
          "area_id": 1,
          "grade": "고위험",
          "excluded": false,
          "length_m": 312,
          "reasons": ["침수흔적 3회 (2010·2011·2022)", "침수흔적 1회 (2022)"],
          "center": [127.0265, 37.4998]
        }
      }
    ]
  },
  "fallback": null
}
```

**응답 최상위**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `rain` | object | 경로 계산에 쓴 강우 (아래 표) |
| `routes` | object[] | 요청한 `modes` 순서의 경로. 경로가 없으면 `[]` |
| `unavoidable_danger_m` | integer \| null | 피할 수 없는 위험 거리 (m): 같은 출발·도착 사이에서 어떤 경로로 가도 지나야 하는 '위험' 이상 구간 길이의 최솟값. 경로가 없으면 (`fallback`) `null` |
| `risk_areas` | GeoJSON FeatureCollection | 경로 주변 위험 면 (아래 설명) |
| `fallback` | object \| null | 경로가 없을 때 임시주거시설 안내. 경로가 있으면 `null` |

- 각 경로의 `danger_length_m − unavoidable_danger_m` 이 그 경로에서 피할 수 있었던 위험 거리입니다 (0 이면 이미 가장 덜 위험한 경로).
- 출발지·도착지 주변이 침수 구역이면 이 값이 0 보다 큽니다. 예) "출발지 주변이 침수 구역이라 최소 292m 는 어느 길로 가도 지나야 해요". 안내 문구를 언제 띄울지는 FE 가 정합니다.
- 통행 제외 구간은 지나가지 않는 것으로 계산합니다 (경로 탐색과 같음).

**`rain`**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `rain_1h_mm` | number | 경로 계산에 쓴 1시간 강우 (mm). `assumed` 면 가정 값 50 |
| `updated_at` | string \| null | 강우 관측 시각. `rain_mm` 시나리오나 `assumed` 면 `null` |
| `scenario` | boolean | `rain_mm`·`closures` 가정으로 계산했으면 `true` → 화면에 "시나리오" 표시 |
| `source_label` | string | 강우 출처 문구, 그대로 표시하면 됨: `서울시 강우량계` / `기상청 방재 AWS` / `기상청 초단기실황` / `직전 관측값` / `실시간 강우 미확인 · 시간당 50mm 가정` / `시나리오 강우` (v1.6) |
| `assumed` | boolean | 모든 강우 출처가 실패해 가정 강우(50mm, 과거 침수 구간을 모두 피하는 값)로 계산했으면 `true` → "실시간 강우를 확인하지 못해 조심하는 쪽으로 안내" 같은 표시 권장 (v1.6) |

**`routes[]`**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `mode` | string | `shortest` / `balanced` / `safety` |
| `distance_m` | integer | 경로 길이 (m) |
| `duration_min` | integer | 소요 시간 (분, 올림). 강우에 따른 보행 속도로 계산 |
| `walk_speed_mps` | number | 적용한 보행 속도 (m/s). 1시간 강우 1mm 미만 1.2, 20mm 미만 1.05, 20mm 이상 0.9 |
| `detour_min` | integer | 최단 경로보다 더 걸리는 시간 (분). 최단은 0 |
| `risk_segment_count` | integer | '위험' 등급 이상 구간 수 (구간은 최대 25m). 화면에는 `danger_section_count` 를 쓰세요 |
| `danger_length_m` | integer | '위험' 등급 이상 구간의 길이 합 (m). 비교 카드의 "위험 구간 통과 거리" |
| `caution_length_m` | integer | '주의' 등급 구간(위험도 0.3 이상 0.6 미만)의 길이 합 (m). `danger_length_m` 과 겹치지 않음 |
| `risk_cost` | number | 누적 위험: 경로의 모든 구간에 대해 위험도 × 길이(m) 를 더한 값. 클수록 위험에 오래 노출됨 |
| `max_grade` | string | 경로에서 가장 높은 등급: `안전` / `주의` / `위험` / `고위험`. 위험 구간을 1개만 지나도 그 등급이 됨 |
| `route_grade` | string | 경로 대표 등급 (비교 카드의 "위험도"): `안전` / `주의` / `위험`. '위험' 이상 구간 통과 거리(`danger_length_m`)가 100m 이상이면 `위험`. 아니면서 '위험' 구간이 조금이라도 있거나 '주의' 구간 통과 거리(`caution_length_m`)가 100m 이상이면 `주의`. 그 외 `안전` |
| `geometry` | GeoJSON LineString | 경로 선 `[경도, 위도]` 목록. 요청한 출발 지점에서 시작해 도착 지점에서 끝남 |
| `hazards` | object[] | 경로 위 '위험' 등급 이상 구간, 25m 단위 하나씩 (경로 선 위 덧칠용). 없으면 `[]` |
| `danger_sections` | object[] | 경로 위에서 이어진 '위험' 이상 구간을 한 곳으로 묶은 목록 (화면의 "왜 이 길을 피하나요?"). 없으면 `[]` |
| `danger_section_count` | integer | `danger_sections` 개수. 비교 카드의 "위험 구간 N곳" |

**`hazards[]`**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `segment_id` | integer | 구간 번호 (최대 25m 구간) |
| `grade` | string | `위험` / `고위험` |
| `risk` | number | 위험도 (0~1) |
| `location` | `[경도, 위도]` | 구간 가운데 위치 |
| `reasons` | string[] | 위험 이유 태그. [6. 참고 값](#6-참고-값) 참고 |

- `hazards` 는 25m 단위라 같은 도로의 이어진 구간이 여러 개로 나옵니다. 개수·목록은 서버가 묶은 `danger_sections` 를 쓰세요.

**`danger_sections[]`**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `grade` | string | 묶인 구간 중 가장 높은 등급: `위험` / `고위험` |
| `length_m` | integer | 묶인 '위험' 이상 구간의 길이 합 (m). 모든 곳의 합 = `danger_length_m` (반올림 오차 제외) |
| `segment_ids` | integer[] | 묶인 구간 번호 (경로 순서, `hazards[].segment_id` 와 같은 번호) |
| `location` | `[경도, 위도]` | 묶음 가운데쯤 구간의 가운데 위치 |
| `reasons` | string[] | 묶인 구간들의 이유 태그 합집합 (많은 구간에 붙은 태그부터) |

- 경로 순서대로 '위험' 이상 구간을 이어 붙이고, 사이에 낀 안전한 길이 25m 이하면 같은 곳으로 봅니다.
- 두 경로의 `segment_ids` 를 비교하면 안전 경로가 실제로 피한 곳을 알 수 있습니다 (예: 최단 경로의 곳 중 `segment_ids` 가 안전 경로와 하나도 겹치지 않는 곳).

**`risk_areas`**

경로 후보들 주변 150m 안의 '위험' 이상·통행 제외 구간을 등급별 면으로 묶은 GeoJSON FeatureCollection 입니다. 경로를 보여 주는 동안 지도에는 이 면만 그리면 됩니다 (`/api/risk-layer` 대신). `features[]` 는 [`/api/risk-layer?shape=area`](#응답-200-shapearea) 와 같은 모양입니다. 경로가 없으면 (`fallback`) 빈 `features` 입니다.

### 응답 200: 경로가 없을 때 (임시주거시설 안내)

통행 제외 때문에 목적지까지 갈 수 있는 경로가 없으면, `routes` 를 빈 배열로 두고 `fallback` 에 가장 가까운 이재민 임시주거시설을 담아 보냅니다.

```json
{
  "rain": { "rain_1h_mm": 80.0, "updated_at": null, "scenario": true,
            "source_label": "시나리오 강우", "assumed": false },
  "routes": [],
  "unavoidable_danger_m": null,
  "risk_areas": { "type": "FeatureCollection", "features": [] },
  "fallback": {
    "type": "shelter",
    "shelter_id": "746",
    "name": "역삼1문화센터",
    "address": "서울특별시 강남구 역삼로7길 16",
    "capacity": 98,
    "location": [127.033266, 37.495395],
    "reachable": true,
    "distance_m": 650,
    "duration_min": 13,
    "geometry": {
      "type": "LineString",
      "coordinates": [[127.0276, 37.4979], [127.0301, 37.4968], [127.033266, 37.495395]]
    },
    "reason": "통행 제외 구간 때문에 목적지까지 갈 수 있는 경로가 없습니다."
  }
}
```

**`fallback`**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `type` | string | 항상 `shelter` |
| `shelter_id` | string | 시설 번호 |
| `name` | string | 시설 이름 |
| `address` | string | 주소 |
| `capacity` | integer \| null | 수용 인원 (자료가 없으면 `null`) |
| `location` | `[경도, 위도]` | 시설 위치 |
| `reachable` | boolean | 출발지에서 시설까지 걸어갈 수 있는 경로가 있으면 `true` |
| `distance_m` | integer | `reachable: true` 면 시설까지 경로 길이, `false` 면 직선거리 (m) |
| `duration_min` | integer \| null | 시설까지 소요 시간 (분). `reachable: false` 면 `null` |
| `geometry` | GeoJSON LineString \| null | 시설까지 경로 선 (균형 모드). `reachable: false` 면 `null` |
| `reason` | string | 목적지 경로가 없는 이유 (화면에 그대로 표시 가능) |

- 경로가 있는 시설 중 가장 가까운 곳을 안내합니다.
- 시설까지 가는 길도 모두 막혔으면 직선거리로 가장 가까운 시설의 위치·주소만 보냅니다 (`reachable: false`).
- 경로가 있을 때 `fallback` 은 항상 `null` 입니다.

### 오류

| HTTP | code | 상황 |
| --- | --- | --- |
| 400 | `OUT_OF_PILOT_AREA` | 출발지나 도착지가 시범 지역(강남역 반경 1km) 밖 |
| 404 | `NO_ROUTE` | 경로도, 안내할 임시주거시설도 없음 (서버가 시설 자료를 읽지 못한 경우) |
| 422 | `INVALID_REQUEST` | 요청 형식 오류 (필수 값 누락, 없는 모드, `rain_mm` 이 0~200 밖, `closures` 20개 초과 등) |
| 503 | `DATA_UNAVAILABLE` | 서버가 위험도를 계산할 수 없음. v1.6 부터 강우는 항상 정해지므로 서버 오류이거나 `SCHEDULER_ENABLED=false`(수집하지 않는 개발·시연 모드)일 때만. `rain_mm` 을 주면 발생하지 않음 |

---

## 2. GET `/api/risk-layer`

지도 화면 범위 안의 구간별 위험 등급을 GeoJSON 으로 돌려줍니다. 지도를 움직일 때마다 호출합니다.
`shape=area` 를 주면 25m 구간 대신 이어진 '위험' 이상 구간을 등급별 면으로 묶어 돌려줍니다 (지도 표시는 이쪽을 권장).

### 요청

```
GET /api/risk-layer?bbox=127.020,37.492,127.035,37.505
GET /api/risk-layer?bbox=127.020,37.492,127.035,37.505&rain_mm=60&closures=127.0263,37.5010
GET /api/risk-layer?bbox=127.020,37.492,127.035,37.505&shape=area
```

| 파라미터 | 필수 | 형식 | 설명 |
| --- | --- | --- | --- |
| `bbox` | O | `최소경도,최소위도,최대경도,최대위도` | 지도 화면 범위 |
| `rain_mm` | X | 숫자 (0~200) | 발표 시연용 가정 강우. `/api/route` 와 같음 |
| `closures` | X | `경도,위도;경도,위도` (최대 20개) | 발표 시연용 가정 통제 지점. `/api/route` 와 같은 지점을 넣으면 됨 |
| `shape` | X | `line` (기본) / `area` | `line`: 구간별 선 (아래 응답). `area`: 등급별 면 ([응답 200: shape=area](#응답-200-shapearea)) |

- `closures` 는 배열이 아니라 **문자열 하나**입니다 (axios 는 배열을 `closures[]=` 로 보내 서버가 읽지 못함).
  ```js
  const closuresParam = closures.map(({ lat, lng }) => `${lng},${lat}`).join(';')
  await api.get('/api/risk-layer', { params: { bbox, rain_mm, closures: closuresParam || undefined } })
  ```

### 응답 200

```json
{
  "type": "FeatureCollection",
  "updated_at": "2026-11-13T15:50:00+09:00",
  "scenario": false,
  "features": [
    {
      "type": "Feature",
      "geometry": { "type": "LineString", "coordinates": [[127.0276, 37.4979], [127.0279, 37.4981]] },
      "properties": {
        "segment_id": 1024,
        "risk": 0.85,
        "grade": "고위험",
        "excluded": false,
        "reasons": ["침수흔적 3회 (2010·2011·2022)"]
      }
    }
  ]
}
```

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `updated_at` | string \| null | 강우 관측 시각 (`/api/route` 의 `rain.updated_at` 과 같음). `rain_mm` 시나리오면 `null` |
| `scenario` | boolean | 시나리오로 계산했으면 `true` |
| `features[].geometry` | GeoJSON LineString | 구간 선 `[경도, 위도]` 목록 |
| `properties.segment_id` | integer | 구간 번호 (`/api/route` 의 `hazards[].segment_id` 와 같은 번호) |
| `properties.risk` | number | 위험도 (0~1) |
| `properties.grade` | string | `안전` / `주의` / `위험` / `고위험` |
| `properties.excluded` | boolean | `true` 면 통행 제외 구간 (지나갈 수 없음) |
| `properties.reasons` | string[] | 위험 이유 태그 |

- `안전` 등급 구간은 보내지 않습니다. 단, 통행 제외 구간은 등급과 관계없이 보냅니다.
- 비가 오지 않으면 `features` 는 빈 배열일 수 있습니다.

### 응답 200: shape=area

```json
{
  "type": "FeatureCollection",
  "updated_at": "2026-11-13T15:50:00+09:00",
  "scenario": false,
  "features": [
    {
      "type": "Feature",
      "geometry": {
        "type": "Polygon",
        "coordinates": [
          [[127.0262, 37.4996], [127.0268, 37.4996], [127.0268, 37.5001], [127.0262, 37.4996]],
          [[127.0264, 37.4997], [127.0265, 37.4998], [127.0264, 37.4998], [127.0264, 37.4997]]
        ]
      },
      "properties": {
        "area_id": 1,
        "grade": "고위험",
        "excluded": false,
        "length_m": 312,
        "reasons": ["침수흔적 3회 (2010·2011·2022)", "침수흔적 1회 (2022)"],
        "center": [127.0265, 37.4998]
      }
    }
  ]
}
```

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `features[].geometry` | GeoJSON Polygon | `[바깥 고리, 구멍...]`. 고리마다 `[경도, 위도]` 목록 (첫 점 = 끝 점). 길로 둘러싸인 블록은 구멍으로 남음 |
| `properties.area_id` | integer | 응답 안에서의 면 번호 (요청마다 바뀔 수 있음) |
| `properties.grade` | string | 면에 묶인 구간 중 가장 높은 등급. 통행 제외 면이 아니면 `위험` / `고위험` |
| `properties.excluded` | boolean | `true` 면 통행 제외 면 (지나갈 수 없음) |
| `properties.length_m` | integer | 면에 묶인 구간 길이 합 (m) |
| `properties.reasons` | string[] | 묶인 구간들의 이유 태그 합집합 (많은 구간에 붙은 태그부터) |
| `properties.center` | `[경도, 위도]` | 면 안쪽의 한 점 (통행 제외 버튼 위치) |

- '위험' 이상(위험도 0.6 이상)이거나 통행 제외인 구간만 묶습니다. `주의` 는 보내지 않습니다 (비교 카드의 위험 구간 기준과 같음).
- 구간을 12m 부풀려 합쳐서, 맞닿은 구간과 나란한 차도·보도가 면 하나가 됩니다.
- 면끼리는 겹치지 않습니다. 겹치는 곳은 통행 제외 > 고위험 > 위험 순으로 앞 면에 들어갑니다 → 반투명으로 칠해도 색이 두 번 겹치지 않음.
- 표시용 묶음입니다. 경로 계산은 그대로 25m 구간별 위험도를 씁니다.

### 오류

| HTTP | code | 상황 |
| --- | --- | --- |
| 422 | `INVALID_REQUEST` | `bbox` 형식 오류 (숫자 4개가 아니거나 최소값 ≥ 최대값), `rain_mm`·`closures` 형식 오류 |
| 503 | `DATA_UNAVAILABLE` | 서버가 위험도를 계산할 수 없음 (`/api/route` 와 같음). `rain_mm` 을 주면 발생하지 않음 |

---

## 3. GET `/api/observations`

화면 위쪽 강우 상태 바에 표시할 정보입니다. 시나리오와 관계없이 항상 **실제 관측값**입니다.

### 응답 200

```json
{
  "updated_at": "2026-11-13T15:50:00+09:00",
  "delayed": false,
  "rain_1h_mm": 49.5,
  "rain_3h_mm": 85.5,
  "rain_15m_mm": 21.5,
  "forecast_1h_mm": null,
  "source": "seoul",
  "source_label": "서울시 강우량계",
  "assumed": false,
  "badges": [
    { "kind": "confirmed", "label": "호우경보", "source": "기상청 기상특보", "issued_at": "2026-11-13T12:50:00+09:00" },
    { "kind": "estimated", "label": "침수예보 기준 충족", "source": "방재 AWS 15분 강우", "issued_at": null }
  ]
}
```

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `updated_at` | string \| null | 강우 관측 시각. `assumed` 면 `null` |
| `delayed` | boolean | 실시간 자료(서울시·방재 AWS)가 아닌 값(초단기실황·직전 관측값·가정)이면 `true` → 화면에 "갱신 지연" 표시 |
| `rain_1h_mm` | number \| null | 최근 1시간 강우 (mm). `assumed` 면 관측값이 없으므로 `null` |
| `rain_3h_mm` | number \| null | 최근 3시간 강우 (mm). 자료가 없으면 `null` |
| `rain_15m_mm` | number \| null | 최근 15분 강우 (mm). 자료가 없으면 `null` |
| `forecast_1h_mm` | null | 예상 강우. 현재 제공하지 않음 (항상 `null`) |
| `source` | string | 강우 출처 `seoul` / `aws` / `kma` / `previous` / `assumed` (v1.6) |
| `source_label` | string | 화면에 그대로 쓸 출처 문구 (`/api/route` 의 `rain.source_label` 과 같음, v1.6) |
| `assumed` | boolean | 모든 출처가 실패해 관측값이 없으면 `true`. 이때 강우 숫자 대신 `source_label`("실시간 강우 미확인 · 시간당 50mm 가정")을 표시하고 `[추정]` 배지는 오지 않음 (v1.6) |
| `badges` | object[] | 상태 바 배지. 해당 사항이 없으면 `[]` |

**`badges[]`**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `kind` | string | `confirmed` = 공식 발표 정보 **[확인]**, `estimated` = 서비스가 강우로 계산한 정보 **[추정]** |
| `label` | string | 화면에 표시할 글자 |
| `source` | string | 출처 |
| `issued_at` | string \| null | 발효 시각 (`confirmed` 만). `estimated` 는 `null` |

**배지 종류**

| kind | label | 조건 |
| --- | --- | --- |
| `confirmed` | `호우주의보` / `호우경보` | 기상청이 서울동남권(강남·서초)에 발표. 둘 다 있으면 경보만 |
| `estimated` | `침수경보 기준 충족` | 1시간 72mm 이상, 또는 1시간 50mm 이상이면서 3시간 90mm 이상 |
| `estimated` | `침수예보 기준 충족` | 15분 20mm 이상, 또는 1시간 55mm 이상. 침수경보 기준을 충족하면 경보 배지만 보냄 |

`confirmed` 와 `estimated` 는 함께 올 수 있습니다 (최대 2개).

### 오류

| HTTP | code | 상황 |
| --- | --- | --- |
| 503 | `DATA_UNAVAILABLE` | 서버 오류 또는 `SCHEDULER_ENABLED=false` 모드 (v1.6 부터 강우 수집 실패로는 나지 않음) |

---

## 4. 시나리오 (발표 시연용)

발표 날 비가 오지 않아도 폭우 상황을 보여 주기 위한 기능입니다. 같은 출발·도착지로 가정만 바꿔 `/api/route` 와 `/api/risk-layer` 를 다시 호출하면 됩니다.

| 화면 | 파라미터 | 설명 |
| --- | --- | --- |
| 강우 슬라이더 | `rain_mm` | 실제 강우 대신 이 1시간 강우(0~200mm)로 계산 |
| 통제 토글 | `closures` | 실제 도로 통제에 더해, 찍은 지점 반경 30m 안 구간을 통행 제외 |

- 둘 중 하나라도 주면 응답의 `scenario` 가 `true` 입니다.
- `rain_mm` 을 주면 강우 자료가 끊겨도 503 이 나지 않습니다 (발표 중 네트워크가 불안해도 시연 가능).
- 도착지 근처를 `closures` 로 막으면 "경로 없음 → 임시주거시설 안내" 화면을 보여 줄 수 있습니다.
- `/api/observations` 는 시나리오를 받지 않습니다 (강우 상태 바는 항상 실제 관측).

**강우 슬라이더 참고 값** (실제 강남역 보행망 기준)

| `rain_mm` | 결과 |
| --- | --- |
| 0~30 | 위험도 0. 모든 모드가 같은 경로 |
| 약 37~44 | 침수흔적 구간(H=1)이 '주의'. 이 구간을 100m 이상 지나는 경로는 `route_grade` 가 `주의` |
| 약 44 이상 | 침수흔적 구간(H=1, 전체 구간의 약 29%)이 한꺼번에 '위험' |
| 약 49 이상 | 침수흔적이 있는 구간이 '고위험' → 균형·안전 모드가 우회 |
| 55 초과 | 저지대(L) 위험이 깨어나기 시작, 이유 태그에 `저지대 (…)` 추가. 60mm 까지는 경로·거리·등급이 L 반영 전과 같음 |
| 72 이상 | 침수경보 기준 → 침수흔적과 겹치거나 저지대(L≥0.5)인 지하 구간 통행 제외. 저지대 '주의' 구간이 늘어남 |
| 100 | 저지대 위험 최대 (2022.8.8 수준) → 침수흔적 주변 저지대도 '위험'. 예) 신논현역 5번 출구 → 역삼초 균형도 `위험`(135m) |

- 시연에서 강우를 비교할 때는 등급이 한꺼번에 바뀌는 44~45mm 를 피해 40mm·60mm 를 권장합니다. 예) 신논현역 5번 출구 → 역삼초: 40mm 최단 `주의`(주의 구간 781m) vs 균형 `안전` / 60mm 최단 `위험`(위험 구간 781m) vs 균형 `주의`(14m).

---

## 5. 오류 응답 형식

모든 오류는 같은 형식입니다. `error.code` 로 상황을 구분하고, `error.message` 는 그대로 화면에 띄워도 되는 문장입니다.

```json
{ "error": { "code": "OUT_OF_PILOT_AREA", "message": "시범 지역(강남역 반경 1km) 밖입니다." } }
```

422 는 잘못된 필드를 `details` 에 함께 보냅니다.

```json
{
  "error": {
    "code": "INVALID_REQUEST",
    "message": "요청 형식이 올바르지 않습니다.",
    "details": [{ "field": "modes.0", "reason": "Input should be 'shortest', 'balanced' or 'safety'" }]
  }
}
```

| HTTP | code | 상황 | 화면 처리 예 |
| --- | --- | --- | --- |
| 400 | `OUT_OF_PILOT_AREA` | 출발·도착지가 시범 지역 밖 | "강남역 반경 1km 안에서만 이용할 수 있어요" |
| 404 | `NO_ROUTE` | 경로도, 안내할 임시주거시설도 없음 | "지금은 안내할 수 있는 길이 없어요" |
| 404 | `NOT_FOUND` | 없는 주소로 요청 | (개발 오류) |
| 405 | `METHOD_NOT_ALLOWED` | 허용되지 않는 요청 방식 | (개발 오류) |
| 422 | `INVALID_REQUEST` | 요청 형식 오류 | (개발 오류) |
| 503 | `DATA_UNAVAILABLE` | 서버가 위험도를 계산할 수 없음 (v1.6 부터 서버 오류일 때만) | "잠시 후 다시 시도해 주세요" |

---

## 6. 참고 값

**위험 등급**

| 등급 | 위험도 |
| --- | --- |
| `안전` | 0.3 미만 |
| `주의` | 0.3 이상 0.6 미만 |
| `위험` | 0.6 이상 0.8 미만 |
| `고위험` | 0.8 이상 |

**이유 태그 (`reasons`)**

| 태그 예 | 뜻 |
| --- | --- |
| `침수흔적 3회 (2010·2011·2022)` | 과거 침수 기록이 있는 구간 (횟수와 연도) |
| `지하보도`, `지하 구간` 등 | 지하 구간 |
| `저지대 (주변보다 3m 이상 낮음)`, `저지대 (주변보다 1.5m 이상 낮음)` | 주변 평균고도보다 낮은 지형. 1시간 강우 55mm 를 넘을 때만 붙고, 침수흔적·지하 태그 다음에 옴 (v1.5) |
| `침수경보 기준 충족 (지하 구간 통행 제외)` | 강한 비로 통행 제외된 지하 구간 |
| `도로 통제 (전면통제)`, `도로 통제 (땅꺼짐)` | 실제 도로 통제로 통행 제외된 구간 |
| `도로 통제 (시나리오)` | 시연용 `closures` 로 통행 제외된 구간 |

---

## 변경 기록

- v0.1 (10/28): 초안
- v0.1.1 (11/4): 로컬 포트 8080, 오류 응답 형식 통일
- v0.1.2·v0.1.4 (11/9·11/11): 경로 모드 α 확정 (최단 0, 균형 2, 안전 우선 4)
- v0.1.3·v0.1.5·v0.1.6 (11/10~11/12): 세 API 실제 데이터 연결
- v0.1.7~v0.1.8 (11/13): 발표 시연용 시나리오 `rain_mm`·`closures`
- v1.0 (11/13): FE 공유용 최종본. 비교 카드 값 `danger_length_m`·`risk_cost` 추가, 경로가 없으면 404 대신 200 + `fallback` (11/15 서버 반영)
- v1.1 (11/15): `fallback`(임시주거시설 안내)·`danger_length_m`·`risk_cost` 서버 반영
- v1.2 (11/22): 경로 대표 등급 `route_grade` 추가 (비교 카드 위험도는 `max_grade` 대신 이 값 사용)
- v1.3 (11/22): 위험 구역 묶음. `/api/route` 에 `danger_sections`·`danger_section_count`·`risk_areas`, `/api/risk-layer` 에 `shape=area` 추가 (기존 필드·기본 응답은 그대로)
- v1.4 (11/24): `route_grade` 가 '주의' 구간도 봄 ('주의' 구간을 100m 이상 지나면 `주의`). `routes[].caution_length_m`, 최상위 `unavoidable_danger_m`(피할 수 없는 위험 거리) 추가 (기존 필드는 그대로)
- v1.5 (11/30): 위험도에 저지대(L) 반영. 응답 형식은 그대로이고, 이유 태그 `저지대 (주변보다 3m·1.5m 이상 낮음)` 추가 (1시간 55mm 초과일 때). 40·60mm 시연 경로·거리·등급은 그대로, 72mm 이상에서 값이 달라짐 (`docs/lowland.md` 7장)
- v1.5.1 (12/01): 출발·도착·임시주거시설 지점을 지하 통로 안 교차점 대신 50m 안의 가장 가까운 지상 교차점에 붙이고, 출발지가 통행 제외 구간 안이면 가장 가까운 출구까지 먼저 나감 (팀 논의 13번). 응답 형식은 그대로. 72mm 이상에서 지하 통로 위 출발·도착지도 경로가 나오고, 출발지를 `closures` 로 막아도 경로가 나옴 (도착지를 막으면 그대로 임시주거시설 안내)
- v1.6 (12/01): 강우를 못 정해 503 이 나는 경우를 없앰. 서울시 10분 강우 → 방재 AWS 1시간 강우(새로) → 초단기실황·직전 관측값 중 최근 것 → 가정 50mm 순서. 서버가 막 깨어나 스냅샷이 없으면 요청 중 수집하고 기다림(보통 몇 초). `/api/route` 의 `rain` 과 `/api/observations` 에 `source_label`·`assumed`, `/api/observations` 에 `source` 추가. 가정이면 `/api/observations` 의 `rain_1h_mm`·`updated_at` 이 `null`. 시나리오(`rain_mm`) 결과는 그대로