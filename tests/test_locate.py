"""가상 지도로 출발·도착 지점을 붙일 교차점(snap) 확인 (팀 논의 13번)

  1 ──(20)── 2 ──(21)── 3          지상 본체 (y=0)
             ║
            (22, 지하)
             ║
             4 ──(23)── 5          지상 길이지만 지하 통로 사이에 낀 조각 (y=-40)
                        ║
                       (24, 지하)
                        ║
                        6          지하 통로 안 (지하 구간에만 붙음, y=-80)

괄호 안 숫자는 segment_id, ║ 는 지하 구간(U=1).
"""

import math

from app.config import Settings
from routing.graph import build_graph
from routing.locate import NodeIndex, surface_nodes

NODES = [
    {"node_id": 1, "x": 0, "y": 0}, {"node_id": 2, "x": 100, "y": 0}, {"node_id": 3, "x": 200, "y": 0},
    {"node_id": 4, "x": 100, "y": -40}, {"node_id": 5, "x": 140, "y": -40},
    {"node_id": 6, "x": 140, "y": -80},
]
SEGMENTS = [
    {"segment_id": 20, "u": 1, "v": 2, "length": 100, "U": 0},
    {"segment_id": 21, "u": 2, "v": 3, "length": 100, "U": 0},
    {"segment_id": 22, "u": 2, "v": 4, "length": 40, "U": 1},
    {"segment_id": 23, "u": 4, "v": 5, "length": 40, "U": 0},
    {"segment_id": 24, "u": 5, "v": 6, "length": 40, "U": 1},
]
S = Settings(_env_file=None)   # snap_surface_max_m = 50


def test_surface_nodes_drop_underground_and_trapped_fragment():
    # 6 은 지하 구간에만 붙어 있고, 4·5 는 지상 길(23)로 이어져 있어도 지하를 거쳐야만 본체로 나간다
    assert surface_nodes(build_graph(SEGMENTS, NODES)) == {1, 2, 3}


def test_surface_nodes_drop_small_island():
    # 지하 구간이 없으면 가장 큰 덩어리 전체. 따로 떨어진 작은 섬(7–8)은 붙여도 경로가 없으므로 뺀다
    nodes = [*NODES, {"node_id": 7, "x": 500, "y": 500}, {"node_id": 8, "x": 520, "y": 500}]
    segments = [{**s, "U": 0} for s in SEGMENTS] + [{"segment_id": 25, "u": 7, "v": 8, "length": 20, "U": 0}]
    assert surface_nodes(build_graph(segments, nodes)) == {1, 2, 3, 4, 5, 6}


def test_surface_nodes_empty_when_all_underground():
    segments = [{**s, "U": 1} for s in SEGMENTS]
    assert surface_nodes(build_graph(segments, NODES)) == set()
    # 지상 교차점이 하나도 없으면 snap 은 nearest 와 같다
    index = NodeIndex(build_graph(segments, NODES))
    assert index.snap(100, -38, S) == index.nearest(100, -38)


def test_snap_prefers_surface_node():
    index = NodeIndex(build_graph(SEGMENTS, NODES))
    # 지하 통로 위(4 에서 2m)에서 찍으면 nearest 는 4, snap 은 38m 떨어진 지상 교차점 2
    assert index.nearest(100, -38) == (4, 2.0)
    assert index.snap(100, -38, S) == (2, 38.0)
    # 지상 교차점이 가장 가까우면 nearest 와 같다
    assert index.snap(10, 3, S) == index.nearest(10, 3)


def test_snap_falls_back_to_nearest_beyond_limit():
    index = NodeIndex(build_graph(SEGMENTS, NODES))
    # 6 바로 옆: 가장 가까운 지상 교차점(3)까지 약 104m > 50m → 지하 쪽이라도 가장 가까운 6
    node, dist = index.snap(140, -85, S)
    assert node == 6
    assert math.isclose(dist, 5.0)


def test_snap_limit_from_settings():
    index = NodeIndex(build_graph(SEGMENTS, NODES))
    # 기준을 30m 로 줄이면 38m 떨어진 지상 교차점 2 대신 4
    assert index.snap(100, -38, Settings(_env_file=None, snap_surface_max_m=30))[0] == 4
    assert index.snap(100, -38, Settings(_env_file=None, snap_surface_max_m=40))[0] == 2
