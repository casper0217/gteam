"""검증된 방향 전환만 허용하는 건물 그래프 경로 탐색."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import networkx as nx


Arc = tuple[str, str, str, str, float]


def _oriented_arcs(graph: Mapping[str, Any]) -> Iterator[Arc]:
    vertices = set(graph.get("vertices", []))
    for edge in graph.get("edges", []):
        if edge.get("verification") != "verified":
            continue
        start, end = edge.get("from"), edge.get("to")
        distance = edge.get("distance_m")
        if start not in vertices or end not in vertices or start == end:
            continue
        if not isinstance(distance, (int, float)) or distance < 0:
            continue
        edge_id = edge["id"]
        yield edge_id, "forward", start, end, float(distance)
        if edge.get("bidirectional") is True:
            yield edge_id, "reverse", end, start, float(distance)


def find_shortest_route(
    graph: Mapping[str, Any], start: str, end: str
) -> dict[str, Any] | None:
    """승인된 연속 전환으로만 구성된 최단 경로를 반환합니다.

    거리가 미측정된 엣지는 최단거리 비교에 포함하지 않습니다. 단일 엣지는
    양방향 속성에 따라 이동할 수 있지만, 두 엣지 이상을 잇는 회전은
    `verified_transitions`의 방향까지 일치해야 합니다.
    """
    vertices = set(graph.get("vertices", []))
    if start not in vertices or end not in vertices:
        return None
    if start == end:
        return {
            "status": "same_building",
            "vertices": [start],
            "edge_ids": [],
            "directions": [],
            "distance_m": None,
        }

    arcs = list(_oriented_arcs(graph))
    transitions = {
        (
            item.get("incoming_edge_id"),
            item.get("incoming_direction"),
            item.get("via_building_id"),
            item.get("outgoing_edge_id"),
            item.get("outgoing_direction"),
        )
        for item in graph.get("verified_transitions", [])
    }

    source, target = ("__virtual__", "source"), ("__virtual__", "target")
    route_graph = nx.DiGraph()
    route_graph.add_node(source)
    route_graph.add_node(target)

    for arc in arcs:
        edge_id, direction, arc_start, arc_end, distance = arc
        state = (edge_id, direction, arc_start, arc_end)
        route_graph.add_node(state, arc=arc)
        if arc_start == start:
            route_graph.add_edge(source, state, weight=distance)
        if arc_end == end:
            route_graph.add_edge(state, target, weight=0.0)

    for incoming in arcs:
        in_id, in_direction, _, via, _ = incoming
        for outgoing in arcs:
            out_id, out_direction, out_start, _, out_distance = outgoing
            if via != out_start:
                continue
            transition = (in_id, in_direction, via, out_id, out_direction)
            if transition not in transitions:
                continue
            in_state = (in_id, in_direction, incoming[2], incoming[3])
            out_state = (out_id, out_direction, outgoing[2], outgoing[3])
            route_graph.add_edge(in_state, out_state, weight=out_distance)

    try:
        states = nx.dijkstra_path(route_graph, source, target, weight="weight")
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return None

    path_arcs = [route_graph.nodes[state]["arc"] for state in states[1:-1]]
    distance_m = nx.path_weight(route_graph, states, weight="weight")
    return {
        "status": "ok",
        "vertices": [start, *(arc[3] for arc in path_arcs)],
        "edge_ids": [arc[0] for arc in path_arcs],
        "directions": [arc[1] for arc in path_arcs],
        "distance_m": distance_m,
    }

