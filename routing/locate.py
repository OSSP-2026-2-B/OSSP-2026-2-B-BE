"""좌표 변환, 시범 지역 검사, 가장 가까운 교차점 찾기

요청은 위도·경도(WGS84, EPSG:4326)로 오고, 보행망은 미터 좌표(EPSG:5186)로 되어 있다.
"""

import math

import networkx as nx
import numpy as np
from pyproj import Transformer

from app.config import Settings, settings

_TO_5186 = Transformer.from_crs("EPSG:4326", "EPSG:5186", always_xy=True)
_TO_4326 = Transformer.from_crs("EPSG:5186", "EPSG:4326", always_xy=True)


def to_xy(lat: float, lng: float) -> tuple[float, float]:
    """위도·경도 → 미터 좌표 (x, y)"""
    x, y = _TO_5186.transform(lng, lat)
    return x, y


def to_lnglat(x: float, y: float) -> list[float]:
    """미터 좌표 → GeoJSON 순서 [경도, 위도] (소수 6자리 ≈ 10cm)"""
    lng, lat = _TO_4326.transform(x, y)
    return [round(lng, 6), round(lat, 6)]


def to_lnglat_arrays(x, y):
    """미터 좌표 배열 → (경도 배열, 위도 배열). 면 외곽선처럼 점이 많을 때 한 번에 바꾼다"""
    return _TO_4326.transform(x, y)


def in_pilot_area(lat: float, lng: float, s: Settings = settings) -> bool:
    """강남역 중심에서 반경(1km)에 존재하는지 여부"""
    cx, cy = to_xy(s.pilot_center_lat, s.pilot_center_lon)
    x, y = to_xy(lat, lng)
    return math.hypot(x - cx, y - cy) <= s.pilot_radius_m


def surface_nodes(G: nx.MultiGraph) -> set[int]:
    """지상 교차점: 지하 구간(U=1)을 빼도 지상 보행망 본체(가장 큰 덩어리)에 이어진 교차점 (팀 논의 13번).

    빠지는 것은 ① 지하 구간에만 붙은 교차점(지하 통로 안) ② 지상 길로 이어져 있어도 지하를 거쳐야만
    본체로 나갈 수 있는 짧은 조각(강남역 사거리 지하 통로 사이 등). 출발·도착을 이런 곳에 붙이면
    큰비(규칙 2)에 지하 구간이 막혔을 때 경로가 없어진다.
    """
    surface = nx.Graph()
    surface.add_nodes_from(G.nodes)
    surface.add_edges_from((u, v) for u, v, d in G.edges(data=True) if not d.get("U", 0))
    if surface.number_of_edges() == 0:
        return set()
    return set(max(nx.connected_components(surface), key=len))


class NodeIndex:
    """가장 가까운 교차점 찾기."""

    def __init__(self, G: nx.MultiGraph):
        self.ids = list(G.nodes)
        self.xy = np.array([(G.nodes[n]["x"], G.nodes[n]["y"]) for n in self.ids])
        surface = surface_nodes(G)
        self.surface = np.array([n in surface for n in self.ids], dtype=bool)

    def nearest(self, x: float, y: float) -> tuple[int, float]:
        """(교차점 번호, 그 교차점까지 거리 m). 지상·지하를 가리지 않는다"""
        d = np.hypot(self.xy[:, 0] - x, self.xy[:, 1] - y)
        i = int(d.argmin())
        return self.ids[i], float(d[i])

    def snap(self, x: float, y: float, s: Settings = settings) -> tuple[int, float]:
        """사용자가 찍은 지점을 붙일 교차점 (출발·도착·임시주거시설). (교차점 번호, 거리 m)

        snap_surface_max_m(50m) 안의 가장 가까운 지상 교차점. 그 안에 지상 교차점이 없을 때만 nearest.
        지하 통로 바로 위 거리에서 찍어도 지하 교차점이 아니라 근처 지상 교차점에서 출발한다.
        """
        d = np.hypot(self.xy[:, 0] - x, self.xy[:, 1] - y)
        if self.surface.any():
            ds = np.where(self.surface, d, np.inf)
            i = int(ds.argmin())
            if ds[i] <= s.snap_surface_max_m:
                return self.ids[i], float(d[i])
        i = int(d.argmin())
        return self.ids[i], float(d[i])