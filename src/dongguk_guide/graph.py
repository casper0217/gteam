"""검증된 방향 전환만 허용하는 건물 그래프 경로 탐색."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from math import isfinite
from typing import Any

import networkx as nx


Arc = tuple[str, str, str, str, float | None, str | None, str | None]


def _oriented_arcs(graph: Mapping[str, Any]) -> Iterator[Arc]:
    vertices = set(graph.get("vertices", []))
    for edge in graph.get("edges", []):
        if edge.get("verification") != "verified":
            continue
        start, end = edge.get("from"), edge.get("to")
        distance = edge.get("distance_m")
        from_floor, to_floor = edge.get("from_floor"), edge.get("to_floor")
        if start not in vertices or end not in vertices:
            continue
        if start == end and (not from_floor or not to_floor or from_floor == to_floor):
            continue
        if distance is not None and (type(distance) not in (int, float) or not isfinite(distance) or distance < 0):
            continue
        edge_id = edge["id"]
        weight = float(distance) if distance is not None else None
        yield edge_id, "forward", start, end, weight, from_floor, to_floor
        if edge.get("bidirectional") is True:
            yield edge_id, "reverse", end, start, weight, to_floor, from_floor


def find_shortest_route(
    graph: Mapping[str, Any], start: str, end: str, *,
    start_floor: str | None = None, end_floor: str | None = None,
) -> dict[str, Any] | None:
    """승인된 연속 전환으로만 구성된 최단 경로를 반환합니다.

    측정된 경로를 우선 비교합니다. 측정된 경로가 없으면 검증된 연결 순서와
    null 거리를 반환합니다. 두 엣지 이상을 잇는 회전은
    `verified_transitions`의 방향까지 일치해야 합니다.
    """
    vertices = set(graph.get("vertices", []))
    if start not in vertices or end not in vertices:
        return None
    if start == end and (not start_floor or not end_floor or start_floor == end_floor):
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
        edge_id, direction, arc_start, arc_end, distance, from_floor, to_floor = arc
        state = (edge_id, direction, arc_start, arc_end)
        route_graph.add_node(state, arc=arc)
        if arc_start == start and (not start_floor or not from_floor or start_floor == from_floor):
            route_graph.add_edge(source, state, weight=distance)
        if arc_end == end and (not end_floor or not to_floor or end_floor == to_floor):
            route_graph.add_edge(state, target, weight=0.0)

    for incoming in arcs:
        in_id, in_direction, _, via, _, _, arrival_floor = incoming
        for outgoing in arcs:
            out_id, out_direction, out_start, _, out_distance, departure_floor, _ = outgoing
            if via != out_start or (arrival_floor and departure_floor and arrival_floor != departure_floor):
                continue
            transition = (in_id, in_direction, via, out_id, out_direction)
            if transition not in transitions:
                continue
            in_state = (in_id, in_direction, incoming[2], incoming[3])
            out_state = (out_id, out_direction, outgoing[2], outgoing[3])
            route_graph.add_edge(in_state, out_state, weight=out_distance)

    measured_routes = nx.subgraph_view(
        route_graph,
        filter_edge=lambda start, end: route_graph[start][end]["weight"] is not None,
    )
    try:
        states = nx.dijkstra_path(measured_routes, source, target, weight="weight")
        distance_m = nx.path_weight(measured_routes, states, weight="weight")
    except nx.NetworkXNoPath:
        try:
            states = nx.shortest_path(route_graph, source, target)
        except nx.NetworkXNoPath:
            return None
        distance_m = None

    path_arcs = [route_graph.nodes[state]["arc"] for state in states[1:-1]]
    return {
        "status": "ok",
        "vertices": [start, *(arc[3] for arc in path_arcs)],
        "edge_ids": [arc[0] for arc in path_arcs],
        "directions": [arc[1] for arc in path_arcs],
        "distance_m": distance_m,
    }

