"""등록된 통로를 조합해 지도 형상이 없는 실내 동선의 참고 후보를 만듭니다."""

from __future__ import annotations

from itertools import islice
from typing import Any

import networkx as nx


def reference_courses(data: dict[str, Any], start: str, end: str) -> list[dict[str, Any]]:
    graph = nx.DiGraph()
    registry = data.get("sources", {})
    usable_connections = set()
    for connection in data.get("connections", []):
        if connection.get("access") == "restricted" or connection.get("currently_open") is False:
            continue
        usable_connections.add(connection["id"])
        geometry = connection.get("survey_geometry") or {}
        path = geometry.get("coordinates") if geometry.get("type") == "LineString" else None
        for a, b in (("from", "to"), ("to", "from")):
            floor_a, floor_b = connection[a + "_floor"], connection[b + "_floor"]
            label_a = f"{connection[a]} {floor_a or '(연결층 확인 필요)'}"
            label_b = f"{connection[b]} {floor_b or '(연결층 확인 필요)'}"
            graph.add_edge(connection[a], connection[b], evidence={
                "id": connection["id"], "title": f"{label_a} → {label_b}",
                "kind": connection["kind"], "notes": connection.get("notes", []),
                "from_floor": floor_a, "to_floor": floor_b,
                "path": (path if a == "from" else path[::-1]) if path else None,
                "sources": [registry[key] for key in connection.get("source_refs", []) if key in registry],
            })
    for walk in data.get("documented_walks", []):
        a, b = walk["from"]["name"], walk["to"]["name"]
        links = set(walk.get("connection_ids", []))
        if not links or not links.issubset(usable_connections) or graph.has_edge(a, b):
            continue
        graph.add_edge(a, b, evidence={
            "id": walk["id"], "title": " → ".join([a, *walk["via"], b]),
            "kind": "학교 안내", "notes": [walk["text"]], "from_floor": None, "to_floor": None,
            "sources": [registry[key] for key in walk.get("source_refs", []) if key in registry],
        })

    if start == end or start not in graph or end not in graph:
        return []
    results = []
    try:
        for buildings in islice(nx.shortest_simple_paths(graph, start, end), 3):
            if len(buildings) > 5:
                break
            evidence = [graph[a][b]["evidence"] for a, b in zip(buildings, buildings[1:])]
            steps = []
            for index, item in enumerate(evidence):
                steps.append({"phase": item["kind"], "text": item["title"]})
                if index and (not item["from_floor"] or evidence[index - 1]["to_floor"] != item["from_floor"]):
                    steps.insert(len(steps) - 1, {
                        "phase": "건물 내 이동",
                        "text": f"{buildings[index]}에서 다음 통로로 이어지는 층 이동과 승강기·계단 위치 확인 필요.",
                    })
            results.append({
                "title": evidence[0]["title"] if len(evidence) == 1 else " → ".join(buildings),
                "steps": steps, "evidence": evidence,
            })
    except nx.NetworkXNoPath:
        return []
    return results
