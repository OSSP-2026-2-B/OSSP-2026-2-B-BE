"""위험 회피 경로 탐색 (기획안 3.4, 4.4).

NetworkX A* 로 Cost(e,t) = WalkTime(e) × (1 + α·Risk²) 의 합이 가장 작은 경로를 찾는다.
- 추정 위험은 비용으로만 반영하고,
- 통행 제외 구간(규칙 1·2)은 아예 지나가지 못하게 한다.
- 단, 출발지가 이미 통행 제외 구간 안이면(escape=True) 가장 가까운 출구까지는 나가게 한다 (팀 논의 13번).
"""

import heapq
import math
from dataclasses import dataclass, field

import networkx as nx

from app.config import settings
from routing.cost import segment_cost

DANGER = settings.grade_danger    # '위험' 등급 이상 기준 (위험 구간 수 세기). 등급 경계와 같은 값
CAUTION = settings.grade_caution  # '주의' 등급 기준 (CAUTION ≤ 위험도 < DANGER 인 구간이 '주의')


@dataclass
class RouteResult:
    nodes: list[int]                       # 지나는 교차점 순서
    segment_ids: list[int]                 # 지나는 길 조각 순서
    distance_m: float                      # 실제 거리
    cost: float                            # 비용 합 (위험 페널티 포함)
    risk_segment_count: int                # '위험' 등급 이상 구간 수
    max_risk: float                        # 경로에서 가장 높은 위험도
    risky_segment_ids: list[int] = field(default_factory=list)
    danger_length_m: float = 0.0           # '위험' 등급 이상 구간 길이 합
    caution_length_m: float = 0.0          # '주의' 등급 구간 길이 합 (CAUTION ≤ 위험도 < DANGER)
    risk_cost: float = 0.0                 # Σ 위험도 × 길이
    segment_lengths: list[float] = field(default_factory=list)  # segment_ids 와 같은 순서의 길이


@dataclass
class ExitLeg:
    """출발 교차점에서 통행 제외 구간 밖(출구)까지 나가는 길. 갇히지 않았으면 nodes=[start], edges=[]"""
    nodes: list[int]                       # 출발 교차점 → 출구 교차점
    edges: list[dict] = field(default_factory=list)   # 지나는 길 조각 속성 (segment_id, length, U)

    @property
    def segment_ids(self) -> list[int]:
        return [d["segment_id"] for d in self.edges]

    @property
    def length_m(self) -> float:
        return sum(d["length"] for d in self.edges)


def exit_leg(G: nx.MultiGraph, start: int, excluded: set[int] | None = None) -> ExitLeg | None:
    """출발 교차점의 길이 모두 통행 제외(갇힘)일 때, 제외 구간 안의 길만 따라 가장 가까운 출구까지 가는 길.

    출구 = 통행 제외가 아닌 길이 하나라도 붙은 교차점. 목적지와 상관없이 제외 구간 안을 가장 짧게 걷는 곳이라
    세 모드 모두 같은 출구로 나간다 (행안부 지하공간 침수 행동요령 '즉시 대피').
    - 갇히지 않았으면 ExitLeg([start]) (나갈 필요 없음)
    - 갇혔는데 나갈 출구가 없으면 None
    제외 구간 안 길만 쓰는 다익스트라(길이 기준)로, 처음 꺼낸 출구가 가장 가까운 출구다.
    """
    excluded = excluded or set()

    def is_exit(n: int) -> bool:
        return any(d["segment_id"] not in excluded for _, _, d in G.edges(n, data=True))

    if is_exit(start):
        return ExitLeg([start])

    dist = {start: 0.0}
    prev: dict[int, tuple[int, dict]] = {}
    heap = [(0.0, start)]
    while heap:
        d, n = heapq.heappop(heap)
        if d > dist[n]:
            continue                                  # 더 짧은 길로 이미 꺼낸 교차점
        if n != start and is_exit(n):
            nodes, edges = [n], []
            while n != start:
                n, data = prev[n]
                nodes.append(n)
                edges.append(data)
            return ExitLeg(nodes[::-1], edges[::-1])
        for nb, keyed in G[n].items():
            inside = [e for e in keyed.values() if e["segment_id"] in excluded]
            if not inside:
                continue
            e = min(inside, key=lambda e: e["length"])
            nd = d + e["length"]
            if nd < dist.get(nb, math.inf):
                dist[nb] = nd
                prev[nb] = (n, e)
                heapq.heappush(heap, (nd, nb))
    return None


def find_route(
    G: nx.MultiGraph,
    start: int,
    end: int,
    alpha: float,
    risk: dict[int, float] | None = None,       # segment_id → 위험도 (없으면 0)
    excluded: set[int] | None = None,           # 통행 제외 segment_id
    speed_mps: float = 1.2,
    escape: bool = False,                       # True 면 갇힌 출발지에서 가장 가까운 출구까지 먼저 나감
) -> RouteResult | None:
    """경로가 없으면 None (→ API 에서 임시주거시설 안내).

    escape=True: 출발 교차점의 길이 모두 통행 제외면 exit_leg 로 출구까지 나간 뒤 출구에서 A*.
    나가는 길 구간도 결과(거리·비용·위험 거리)에 들어간다. 도착지가 제외 구간 안이면 그대로 경로 없음.
    """
    risk = risk or {}
    excluded = excluded or set()

    lead = ExitLeg([start])
    if escape and start != end:
        lead = exit_leg(G, start, excluded)
        if lead is None:
            return None

    def edge_cost(data: dict) -> float | None:
        if data["segment_id"] in excluded:
            return None                          # None 이면 NetworkX 가 이 길을 건너뜀
        r = risk.get(data["segment_id"], 0.0)
        return segment_cost(data["length"], r, alpha, speed_mps)

    def weight(u, v, keyed: dict) -> float | None:
        # MultiGraph 는 두 교차점 사이의 길들이 {key: 속성} 으로 들어온다 → 가장 싼 길 선택
        costs = [c for c in (edge_cost(d) for d in keyed.values()) if c is not None]
        return min(costs) if costs else None

    def heuristic(a, b) -> float:
        # 목적지까지 직선거리 ÷ 속도. 실제 비용보다 항상 작거나 같아서 최단 경로가 보장된다
        xa, ya = G.nodes[a]["x"], G.nodes[a]["y"]
        xb, yb = G.nodes[b]["x"], G.nodes[b]["y"]
        return math.hypot(xb - xa, yb - ya) / speed_mps

    try:
        path = nx.astar_path(G, lead.nodes[-1], end, heuristic=heuristic, weight=weight)
    except nx.NetworkXNoPath:
        return None

    # 경로의 교차점 사이마다 실제로 고른 길 조각을 다시 찾아 결과 정리 (나가는 길이 있으면 그 뒤에 이어서)
    edges = list(lead.edges)
    for a, b in zip(path, path[1:], strict=False):
        edges.append(min(
            (d for d in G[a][b].values() if edge_cost(d) is not None),
            key=edge_cost,
        ))

    seg_ids = [d["segment_id"] for d in edges]
    lengths = [d["length"] for d in edges]
    risks = [risk.get(s, 0.0) for s in seg_ids]
    pairs = list(zip(lengths, risks, strict=True))
    risky = [s for s, r in zip(seg_ids, risks, strict=True) if r >= DANGER]
    return RouteResult(
        nodes=lead.nodes + path[1:],
        segment_ids=seg_ids,
        distance_m=sum(lengths),
        # 나가는 길(통행 제외 구간)도 같은 식으로 비용을 매긴다
        cost=sum(segment_cost(length, r, alpha, speed_mps) for length, r in pairs),
        risk_segment_count=len(risky),
        max_risk=max(risks, default=0.0),
        risky_segment_ids=risky,
        danger_length_m=sum(length for length, r in pairs if r >= DANGER),
        caution_length_m=sum(length for length, r in pairs if CAUTION <= r < DANGER),
        risk_cost=sum(length * r for length, r in pairs),
        segment_lengths=lengths,
    )

# '위험' 이상 구간 1m 를 안전한 길 100만 m 처럼 계산 → 위험 거리를 먼저 줄이고, 같으면 짧은 길
DANGER_WEIGHT = 1e6


def min_danger_length(
    G: nx.MultiGraph,
    start: int,
    end: int,
    risk: dict[int, float] | None = None,       # segment_id → 위험도 (없으면 0)
    excluded: set[int] | None = None,           # 통행 제외 segment_id (find_route 와 같이 지나가지 못함)
    escape: bool = False,                       # find_route(escape=True) 와 같이 갇힌 출발지에서 먼저 나감
) -> float | None:
    """출발·도착 사이 어떤 경로로 가도 지나야 하는 '위험' 이상 구간 길이의 최솟값 (m). 경로가 없으면 None.

    가중치를 '위험' 이상 구간은 길이 × DANGER_WEIGHT, 그 외는 길이로 두고 다익스트라로 가장 가벼운 경로를
    찾는다. 위험 구간 1m 가 어떤 우회(시범 지역 안 경로는 수 km)보다 무거우므로, 이 경로의 위험 구간 길이가
    곧 최솟값이다.
    각 경로의 danger_length_m − 이 값 = 그 경로에서 피할 수 있었던 위험 거리 (0 이면 이미 최선).
    escape=True 면 세 모드가 함께 지나는 나가는 길(exit_leg)의 위험 거리도 더한다.
    """
    risk = risk or {}
    excluded = excluded or set()

    lead = ExitLeg([start])
    if escape and start != end:
        lead = exit_leg(G, start, excluded)
        if lead is None:
            return None

    def edge_weight(data: dict) -> float | None:
        if data["segment_id"] in excluded:
            return None
        danger = risk.get(data["segment_id"], 0.0) >= DANGER
        return data["length"] * (DANGER_WEIGHT if danger else 1.0)

    def weight(u, v, keyed: dict) -> float | None:
        # 두 교차점 사이 길이 여러 개면 같은 기준으로 가장 가벼운 길
        ws = [w for w in (edge_weight(d) for d in keyed.values()) if w is not None]
        return min(ws) if ws else None

    try:
        path = nx.dijkstra_path(G, lead.nodes[-1], end, weight=weight)
    except nx.NetworkXNoPath:
        return None

    total = sum(d["length"] for d in lead.edges if risk.get(d["segment_id"], 0.0) >= DANGER)
    for a, b in zip(path, path[1:], strict=False):
        best = min((d for d in G[a][b].values() if edge_weight(d) is not None), key=edge_weight)
        if risk.get(best["segment_id"], 0.0) >= DANGER:
            total += best["length"]
    return total
