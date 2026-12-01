"""캠퍼스 주변 OSM 보행망에서 공유 노드로 이어진 구간만 탐색합니다."""

from __future__ import annotations

import math
from typing import Any

import networkx as nx

NETWORK_DISTANCE_LIMIT_M = 45
BLOCKED_FACILITIES = {"B50"}
PEDESTRIAN_WAYS = {"footway", "pedestrian", "path", "steps"}
RESTRICTED_ACCESS = {"no", "private", "customers", "permit"}


def distance_m(first: tuple[float, float], second: tuple[float, float]) -> float:
    lng1, lat1 = first
    lng2, lat2 = second
    dy = math.radians(lat2 - lat1)
    dx = math.radians(lng2 - lng1) * math.cos(math.radians((lat1 + lat2) / 2))
    return 6371000 * math.hypot(dx, dy)


class CampusWalkNetwork:
    def __init__(self, data: dict[str, Any]):
        self.nodes = {int(key): tuple(point) for key, point in data["nodes"].items()}
        self.entrances = data["entrances"]
        self.graph = nx.DiGraph()
        blocked = set(data["blocked_nodes"])
        for way in data["ways"]:
            tags = way["tags"]
            # A road with a sidewalk tag still describes the road centerline.
            if tags["highway"] not in PEDESTRIAN_WAYS:
                continue
            if tags.get("foot", tags.get("access")) in RESTRICTED_ACCESS:
                continue
            oneway = tags.get("oneway:foot")
            for a, b in zip(way["nodes"], way["nodes"][1:]):
                if a in blocked or b in blocked:
                    continue
                edge = {
                    "weight": distance_m(self.nodes[a], self.nodes[b]), "way_id": way["id"],
                    "steps": tags["highway"] == "steps", "bridge": tags.get("bridge") == "yes",
                }
                if oneway != "-1":
                    self.graph.add_edge(a, b, **edge)
                if oneway not in {"yes", "1", "true"}:
                    self.graph.add_edge(b, a, **edge)

    def _anchors(self, building: str, point: tuple[float, float]) -> list[tuple[int, float]]:
        if building in BLOCKED_FACILITIES:
            return []
        if building in self.entrances:
            return [(node, 0) for node in self.entrances[building] if node in self.graph]
        nearby = sorted((distance_m(point, self.nodes[node]), node) for node in self.graph)
        return [(node, gap) for gap, node in nearby[:3] if gap <= NETWORK_DISTANCE_LIMIT_M]

    def route(
        self,
        start: str,
        end: str,
        start_point: tuple[float, float],
        end_point: tuple[float, float],
    ) -> dict[str, Any] | None:
        destinations = self._anchors(end, end_point)
        best = None
        for start_node, start_gap in self._anchors(start, start_point):
            distances, paths = nx.single_source_dijkstra(self.graph, start_node)
            for end_node, end_gap in destinations:
                if end_node == start_node or end_node not in distances:
                    continue
                walk = distances[end_node]
                score = walk + 2 * (start_gap + end_gap)
                if best is None or score < best[0]:
                    best = (score, walk, paths[end_node], start_gap, end_gap)
        if best is None:
            return None
        _, distance, path, start_gap, end_gap = best
        edges = [self.graph[a][b] for a, b in zip(path, path[1:])]
        return {
            "path": [list(self.nodes[node]) for node in path],
            "distance_m": round(distance),
            "mapped_access": start in self.entrances and end in self.entrances,
            "start_access": start in self.entrances,
            "end_access": end in self.entrances,
            "start_gap_m": round(start_gap),
            "end_gap_m": round(end_gap),
            "has_steps": any(edge["steps"] for edge in edges),
            "way_ids": list(dict.fromkeys(edge["way_id"] for edge in edges)),
        }

    def partial_paths(
        self, start: str, end: str, start_point: tuple[float, float], end_point: tuple[float, float],
    ) -> list[list[list[float]]]:
        if {start, end} & BLOCKED_FACILITIES:
            return []
        sections = []
        for origin, point, target, reverse in (
            (start, start_point, end_point, False), (end, end_point, start_point, True),
        ):
            anchors = self._anchors(origin, point)
            if not anchors:
                continue
            # Keep the closest access candidate; searching farther anchors can jump a barrier.
            node, _ = anchors[0]
            graph = self.graph.reverse(copy=False) if reverse else self.graph
            lengths, paths = nx.single_source_dijkstra(graph, node)
            initial_gap = distance_m(self.nodes[node], target)
            candidates = [
                (distance_m(self.nodes[other], target) + 0.2 * length, other)
                for other, length in lengths.items()
                if length >= 10 and distance_m(self.nodes[other], target) < initial_gap - 10
            ]
            if candidates:
                path = paths[min(candidates)[1]]
                sections.append([list(self.nodes[item]) for item in (path[::-1] if reverse else path)])
        return sections
