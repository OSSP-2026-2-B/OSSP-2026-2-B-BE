"""서비스 설정.
API 키는 .env 에서 읽고, 기준값은 이 파일 한 곳에서 관리한다.
.env 에 같은 이름(대문자)으로 값을 넣으면 코드 수정 없이 덮어쓸 수 있다. 예) ALPHA_BALANCED=6
"""

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---- API 키 (.env) ----
    its_api_key: str = ""         # 국토교통부 재난상황정보 (국가교통정보센터)
    kma_apihub_key: str = ""      # 기상청 API허브 기상특보
    data_go_kr_key: str = ""      # 공공데이터포털 (초단기실황·예보, 방재 AWS)
    seoul_opendata_key: str = ""  # 서울 열린데이터광장 (강우량, 하수관로·하천 수위)
    kakao_rest_key: str = ""      # 카카오 로컬 API

    # ---- 서버 ----
    app_env: str = "local"
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # ---- 회피 강도 α (기획안 4.4 → α 확정 실험 후 2026-11-06 팀 결정: 균형 2, 안전 = 균형 × 2) ----
    alpha_shortest: float = 0.0
    alpha_balanced: float = 2.0
    alpha_safety: float = 4.0

    # ---- 위험 등급 경계: 안전 < 0.3 ≤ 주의 < 0.6 ≤ 위험 < 0.8 ≤ 고위험 ----
    grade_caution: float = 0.3
    grade_danger: float = 0.6
    grade_severe: float = 0.8

    # ---- 경로 대표 등급 route_grade: '위험' 이상·'주의' 구간 통과 거리 기준 ----
    route_danger_length_m: float = 100.0   # 이 거리(m) 이상 지나면 경로 '위험', 그보다 짧으면 '주의'
    route_caution_length_m: float = 100.0  # '주의' 구간을 이 거리(m) 이상 지나면 위험 구간이 없어도 '주의'

    # ---- 지도 위험 면 (risk_areas): 이어진 '위험' 이상 구간을 면 하나로 묶어 표시 ----
    area_buffer_m: float = 12.0           # 구간을 이만큼 부풀려 합친다 (차도·양쪽 보도가 한 면이 되도록)
    area_simplify_m: float = 1.0          # 면 외곽선 단순화 허용 오차
    route_area_corridor_m: float = 150.0  # /api/route 의 risk_areas: 경로 주변 이 거리 안의 구간만
    section_gap_m: float = 25.0           # 경로 위 위험 구간 사이의 안전한 길이 이 길이 이하면 한 곳으로 센다

    # ---- 통행 제외 규칙 2: 서울시 침수경보 상황판단 기준 ----
    flood_warning_1h_mm: float = 72.0      # 1시간 72mm 이상
    flood_warning_1h_alt_mm: float = 50.0  # 또는 1시간 50mm 이상이면서
    flood_warning_3h_mm: float = 90.0      #      3시간 90mm 이상

    # ---- 위험도 함수 파라미터: s 강도, a 시작 강우, b 포화 강우 (mm/h) ----
    risk_h_s: float = 0.85   # H 침수이력
    risk_h_a: float = 30.0
    risk_h_b: float = 50.0
    risk_u_s: float = 0.5    # U 지하 구간
    risk_u_a: float = 30.0
    risk_u_b: float = 72.0
    risk_l_s: float = 0.5    # L 저지대: 기록 없던 저지대의 2022년 침수 비율 50.7% (docs/lowland.md 7장)
    risk_l_a: float = 55.0   # 침수예보 강우 조건(1시간 55mm, o_h_1h_mm)부터 깨어남. 기획서 원안 30
    risk_l_b: float = 100.0  # 2022.8.8 처럼 시간당 100mm 에서 최대. 기획서 원안 50
    risk_w_s: float = 0.6    # W 하천 인접 (확장)
    risk_w_a: float = 30.0
    risk_w_b: float = 72.0

    # ---- O_H: 침수예보 강우 조건 (충족 시 g_H = 1) ----
    o_h_15m_mm: float = 20.0   # 15분 20mm 이상
    o_h_1h_mm: float = 55.0    # 또는 1시간 55mm 이상

    # ---- 통행 제외 규칙 1: 통제 지점 반경 ----
    its_control_radius_m: float = 30.0

    # ---- 저지대 L (preprocess/lowland.py, docs/lowland.md) ----
    lowland_radius_local_m: float = 200.0   # 주변 평균고도 반경 (좁게)
    lowland_radius_wide_m: float = 1000.0   # 주변 평균고도 반경 (넓게)
    lowland_full_m: float = 3.0             # 주변 평균보다 3m 낮으면 L = 1
    lowland_min_l: float = 0.5              # 저지대 기준 (= 1.5m 이상 낮음): 이유 태그·통행 제외 규칙 2
    lowland_dem_path: str = "data/dem5.tif"  # python -m preprocess.dem5 결과 (git 에 안 올라감)

    # ---- 전처리: 보행망·침수이력 ----
    segment_max_m: float = 25.0          # 엣지를 이 길이 이하로 같은 길이 분할
    flood_full_depth_m: float = 0.5      # 침수심 ÷ 0.5m (최대 1)
    flood_nearby_radius_m: float = 30.0  # 흔적과 겹치지 않은 구간: 반경 30m 안이면
    flood_nearby_weight: float = 0.5     # 반경 기록은 × 0.5

    # ---- 수집기 (collectors/) ----
    collector_mode: Literal["live", "fixture"] = "fixture"  # live: 실제 API / fixture: 샘플 응답
    seoul_rain_gu: str = "서초구,강남구"           # 서울시 강우량 API 를 조회할 구
    seoul_rain_gauges: str = "서초구청,강남구청"    # 그중 사용할 강우량계 (1시간 합이 큰 쪽)
    kma_grid_nx: int = 61                          # 초단기실황 격자 (강남구 역삼1동)
    kma_grid_ny: int = 125
    aws_stations: str = "400,401"                  # 방재 AWS 지점 (강남·서초, 2026-11-11 live 확인)
    its_bbox_radius_m: float = 1300.0              # 돌발 통제 지점 조회 범위 (그래프 수집 반경)
    kma_warning_region: str = "L1100100"           # 기상특보 구역: 서울동남권 (강남·서초)  
     
    # ---- 강우 출처 순서 (docs/risk_cache.md '강우를 정하는 순서') ----
    # 서울시 10분 → 방재 AWS 1시간 → 초단기실황·직전 관측값 중 최근 것 → 가정. 어떤 경우에도 강우 값이 있다.
    rain_delay_fallback_min: int = 20   # 서울시·방재 AWS 관측이 이 시간 안이면 실시간 자료로 쓴다
    rain_kma_valid_min: int = 120       # 초단기실황: 정시 관측이 약 40분 뒤 올라와 관측 시각이 최대 100분 전
    rain_previous_max_min: int = 180    # 직전 관측값을 다시 쓸 수 있는 한도 (관측 시각 기준)
    # 모든 출처 실패 시 가정 강우. H 포화(risk_h_b 50) → 과거 침수 구간을 모두 '고위험'으로 보고 피함
    rain_assumed_mm: float = 50.0
    # 요청 때 스냅샷이 이보다 오래되면 그 자리에서 다시 수집 (스케줄러가 멈췄을 때 대비)
    snapshot_max_age_min: int = 35
    collector_timeout_s: float = 5.0    # 수집기 API 한 번 호출 제한 시간 (출처들은 동시에 부른다)

    # ---- 위험도 캐시 ----
    segments_path: str = "data/segments.gpkg"

    # ---- 이재민 임시주거시설 (경로 없음 안내, 팀 논의 10번) ----
    shelters_path: str = "data/shelters.csv"
    # 서울 열린데이터광장 OA-21068 '서울시 이재민임시주거시설' Open API 서비스명 (2026-11-13 live 확인).
    # 비슷한 이름의 TlInetqkP 는 지진겸용(OA-21064) 목록이라 수용인원이 없다.
    seoul_shelter_service: str = "TbGtnVictP"
    shelter_keep_radius_m: float = 2000.0  # 강남역에서 이 거리 안의 시설만 shelters.csv 에 저장
    shelter_snap_max_m: float = 100.0      # 가장 가까운 보행 그래프 노드가 이 거리 안이면 '그래프 안'

    # ---- 수집 주기 ----
    collect_interval_normal_min: int = 30
    collect_interval_rain_min: int = 10
    collect_interval_retry_min: int = 3    # 실시간 출처(서울시·방재 AWS)를 못 썼거나 갱신 실패 시
    scheduler_enabled: bool = True
    rain_detect_mm_per_h: float = 3.0      # 서울시 돌발강우 감지 기준

    # ---- 강우별 보행 속도 m/s (Shi et al., 2017) ----
    walk_speed_no_rain: float = 1.2
    walk_speed_light_rain: float = 1.05
    walk_speed_heavy_rain: float = 0.9
    light_rain_mm_per_h: float = 1.0       # 이 값 이상이면 약한 비 속도
    heavy_rain_mm_per_h: float = 20.0      # 이 값 이상이면 강한 비 속도

    # ---- 시범 지역: 강남역 반경 1km ----
    pilot_center_lat: float = 37.4979
    pilot_center_lon: float = 127.0276
    pilot_radius_m: float = 1000.0

    # ---- 출발·도착 지점을 붙일 교차점 (팀 논의 13번) ----
    snap_surface_max_m: float = 50.0   # 이 거리 안의 가장 가까운 지상 교차점 (없으면 가장 가까운 교차점)

    @property
    def alphas(self) -> dict[str, float]:
        """모드 이름 → α"""
        return {
            "shortest": self.alpha_shortest,
            "balanced": self.alpha_balanced,
            "safety": self.alpha_safety,
        }

    @property
    def seoul_rain_gu_list(self) -> list[str]:
        return _split(self.seoul_rain_gu)

    @property
    def seoul_rain_gauge_list(self) -> list[str]:
        return _split(self.seoul_rain_gauges)

    @property
    def aws_station_list(self) -> list[str]:
        return _split(self.aws_stations)

    @property
    def cors_origin_list(self) -> list[str]:
        return _split(self.cors_origins)


def _split(csv: str) -> list[str]:
    return [o.strip() for o in csv.split(",") if o.strip()]


settings = Settings()