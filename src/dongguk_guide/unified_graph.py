"""OSM 보행망, 출입구 조사, 실내 연결통로를 하나로 결합한 통합 캠퍼스 보행 그래프."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

import networkx as nx

from dongguk_guide.osm_walk import (
    BLOCKED_FACILITIES,
    NETWORK_DISTANCE_LIMIT_M,
    PEDESTRIAN_WAYS,
    RESTRICTED_ACCESS,
    distance_m,
)

FLOOR_RE = re.compile(r"(B\d+층|\d+층)")
ROAD_FALLBACK_WAYS = {"service", "residential", "unclassified", "living_street", "cycleway"}
ROAD_FALLBACK_PENALTY = 1.4
ROAD_ANCHOR_LIMIT_M = 80.0


def _polyline_distance_m(coords: list[list[float]]) -> float:
    if len(coords) < 2:
        return 0.0
    return sum(
        distance_m((a[0], a[1]), (b[0], b[1]))
        for a, b in zip(coords, coords[1:])
    )


def _project_point_to_segment(
    pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float],
) -> tuple[tuple[float, float], float, float]:
    """점 pt에서 선분 (a, b)로 내린 수선의 발(경도, 위도), 거리(m), 비율 t(0..1)를 반환합니다."""
    cos_lat = math.cos(math.radians((a[1] + b[1]) / 2))
    ax, ay = a[0] * cos_lat, a[1]
    bx, by = b[0] * cos_lat, b[1]
    px, py = pt[0] * cos_lat, pt[1]
    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq == 0:
        return a, distance_m(pt, a), 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len_sq))
    proj = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
    return proj, distance_m(pt, proj), t


def _parse_floors(floor_info: str | None) -> list[str]:
    if not floor_info:
        return []
    found = FLOOR_RE.findall(floor_info)
    return list(dict.fromkeys(found))


SCALE_RE = re.compile(r"규모\s*:\s*([^\n]+)")


def _parse_scale_floors(description: str | None) -> list[str]:
    """캠퍼스맵 상세 설명의 '규모 : 지하2층, 지상4층'을 전체 층 목록으로 펼칩니다."""
    match = SCALE_RE.search(description or "")
    if not match:
        return []
    text = match.group(1)
    below = re.search(r"지하\s*(\d+)\s*층", text)
    above = re.search(r"지상\s*(\d+)\s*층", text)
    floors = [f"B{n}층" for n in range(int(below.group(1)), 0, -1)] if below else []
    if above:
        floors += [f"{n}층" for n in range(1, int(above.group(1)) + 1)]
    return floors


WALK_M_PER_MIN = 66.0  # 약 4km/h
FLOOR_CHANGE_MIN = 0.4


def _floor_rank(floor: str) -> int:
    if floor.startswith("B"):
        return -int(floor[1:-1])
    if floor.endswith("층") and floor[:-1].isdigit():
        return int(floor[:-1])
    return 0


class UnifiedCampusGraph:
    """실외 보행로(OSM), 조사 출입구, 실내 계단·승강기·구름다리를 통합한 그래프."""

    def __init__(
        self,
        snapshot_data: dict[str, Any],
        osm_data: dict[str, Any],
        indoor_data: dict[str, Any],
        survey_data: dict[str, Any] | None = None,
        pedestrian_bridges_data: dict[str, Any] | None = None,
        user_survey_points: list[dict[str, Any]] | None = None,
    ) -> None:
        self.buildings: dict[str, dict[str, Any]] = {}
        self.name_to_id: dict[str, str] = {}
        for item in snapshot_data.get("buildings", []):
            bid = item["id"]
            lat = float(item["latitude"])
            lng = float(item["longitude"])
            floors = list(dict.fromkeys(
                _parse_scale_floors(item.get("description")) + _parse_floors(item.get("floor_info"))
            ))
            self.buildings[bid] = {
                "id": bid,
                "name": item["name"],
                "map_no": item.get("map_no"),
                "point": (lng, lat),
                "floors": sorted(set(floors) | {"1층"}, key=_floor_rank),
            }
            self.name_to_id[item["name"]] = bid

        self.osm_nodes: dict[int, tuple[float, float]] = {
            int(k): (float(v[0]), float(v[1])) for k, v in osm_data.get("nodes", {}).items()
        }
        self.osm_entrances: dict[str, list[int]] = osm_data.get("entrances", {})
        self.blocked_osm_nodes: set[int] = set(osm_data.get("blocked_nodes", []))
        self.survey_records: dict[str, dict[str, Any]] = {
            r["building_id"]: r for r in (survey_data or {}).get("records", [])
        }
        self.indoor_data = indoor_data

        # 야외 보행망 전용 그래프 (차도 중심선 제외)
        self.outdoor_graph = nx.DiGraph()
        # 통합 그래프 (야외 + 출입구 + 건물 층 + 계단/승강기/구름다리)
        self.graph = nx.DiGraph()
        self.node_meta: dict[str, dict[str, Any]] = {}
        self.building_anchors: dict[str, list[dict[str, Any]]] = {}

        self._build_outdoor_osm(osm_data)
        self._build_pedestrian_bridges(pedestrian_bridges_data or {})
        self._build_building_nodes_and_entrances()
        self._build_indoor_connections(indoor_data)
        if user_survey_points:
            self.apply_user_survey_points(user_survey_points)
        for bid in self.buildings:
            if bid not in BLOCKED_FACILITIES:
                self._link_building_floors(bid)

    def _building_floor_nodes(self, bid: str) -> list[str]:
        nodes = [
            meta["floor"] for meta in self.node_meta.values()
            if meta.get("kind") == "building_floor" and meta.get("building_id") == bid
        ]
        return sorted(set(nodes), key=_floor_rank)

    def _link_building_floors(self, bid: str) -> None:
        """건물 안의 인접 층을 계단(위치 추정)으로, 정차층이 확인된 승강기를 승강기로 연결합니다."""
        info = self.buildings[bid]
        pt = info["point"]
        floors = self._building_floor_nodes(bid)
        stale = [
            (u, v) for u, v, data in self.graph.edges(data=True)
            if data.get("verification") == "inferred_indoor"
            and self.node_meta.get(u, {}).get("building_id") == bid
        ]
        self.graph.remove_edges_from(stale)
        for fl_a, fl_b in zip(floors, floors[1:]):
            na, nb = f"bldg:{bid}:{fl_a}", f"bldg:{bid}:{fl_b}"
            for u, v, fa, fb in ((na, nb, fl_a, fl_b), (nb, na, fl_b, fl_a)):
                self.graph.add_edge(
                    u, v,
                    weight=15.0,
                    distance_m=12.0,
                    type="stairs",
                    steps=True,
                    step_free=False,
                    verification="inferred_indoor",
                    building_id=bid,
                    floor=fa,
                    from_floor=fa,
                    to_floor=fb,
                    coordinates=[list(pt), list(pt)],
                    label=f"{info['name']} 내부 계단 ({fa} → {fb})",
                )

        ev = self.elevator_by_bldg.get(bid)
        if ev and isinstance(ev.get("stops"), list) and len(ev["stops"]) >= 2:
            for s in ev["stops"]:
                nid = f"bldg:{bid}:{s}"
                if nid not in self.node_meta:
                    self._add_node(nid, kind="building_floor", building_id=bid, floor=s, coord=list(pt))
            stops = [s for s in ev["stops"] if f"bldg:{bid}:{s}" in self.node_meta]
            for i, fa in enumerate(stops):
                for fb in stops[i + 1:]:
                    na, nb = f"bldg:{bid}:{fa}", f"bldg:{bid}:{fb}"
                    for u, v, f1, f2 in ((na, nb, fa, fb), (nb, na, fb, fa)):
                        self.graph.add_edge(
                            u, v,
                            weight=20.0,
                            distance_m=0.0,
                            type="elevator",
                            steps=False,
                            step_free=True,
                            verification="verified",
                            building_id=bid,
                            floor=f1,
                            from_floor=f1,
                            to_floor=f2,
                            coordinates=[list(pt), list(pt)],
                            label=f"{info['name']} 승강기 ({f1} → {f2})",
                        )

    def ensure_floor(self, bid: str, floor: str | None) -> None:
        """자료에 없던 층을 사용자가 말한 경우 층 노드를 만들고 계단 연결을 갱신합니다."""
        if not floor or bid not in self.buildings or bid in BLOCKED_FACILITIES:
            return
        if not FLOOR_RE.fullmatch(floor):
            return
        node_id = f"bldg:{bid}:{floor}"
        if node_id in self.node_meta:
            return
        self._add_node(
            node_id, kind="building_floor", building_id=bid, floor=floor,
            coord=list(self.buildings[bid]["point"]),
        )
        self._link_building_floors(bid)

    def _add_node(self, node_id: str, **meta: Any) -> None:
        self.node_meta[node_id] = meta
        self.graph.add_node(node_id, **meta)

    def _build_outdoor_osm(self, osm_data: dict[str, Any]) -> None:
        for way in osm_data.get("ways", []):
            tags = way.get("tags", {})
            highway = tags.get("highway")
            is_pedestrian = highway in PEDESTRIAN_WAYS
            is_road_fallback = highway in ROAD_FALLBACK_WAYS
            if not is_pedestrian and not is_road_fallback:
                continue
            if tags.get("foot", tags.get("access")) in RESTRICTED_ACCESS:
                continue
            oneway = tags.get("oneway:foot") if is_pedestrian else None
            is_steps = highway == "steps"
            is_bridge = tags.get("bridge") == "yes"
            if is_road_fallback:
                seg_type = "campus_road"
                label = "교내 도로(보행로 미구간)"
            else:
                seg_type = "stairs" if is_steps else ("skybridge" if is_bridge else "walk")
                label = "야외 계단" if is_steps else ("교내 다리" if is_bridge else "야외 보행로")

            for a, b in zip(way["nodes"], way["nodes"][1:]):
                if a in self.blocked_osm_nodes or b in self.blocked_osm_nodes:
                    continue
                if a not in self.osm_nodes or b not in self.osm_nodes:
                    continue
                pt_a, pt_b = self.osm_nodes[a], self.osm_nodes[b]
                dist = distance_m(pt_a, pt_b)
                na, nb = f"osm:{a}", f"osm:{b}"
                if na not in self.node_meta:
                    self._add_node(na, kind="junction", coord=list(pt_a), floor="야외", osm_id=a)
                if nb not in self.node_meta:
                    self._add_node(nb, kind="junction", coord=list(pt_b), floor="야외", osm_id=b)

                attrs = {
                    "weight": dist * ROAD_FALLBACK_PENALTY if is_road_fallback else dist,
                    "distance_m": dist,
                    "type": seg_type,
                    "steps": is_steps,
                    "step_free": not is_steps,
                    "is_road_fallback": is_road_fallback,
                    "verification": "verified",
                    "floor": "야외",
                    "from_floor": "야외",
                    "to_floor": "야외",
                    "way_id": way["id"],
                    "label": label,
                }
                if oneway != "-1":
                    if is_pedestrian:
                        self.outdoor_graph.add_edge(a, b, **attrs)
                    self.graph.add_edge(na, nb, coordinates=[list(pt_a), list(pt_b)], **attrs)
                if oneway not in {"yes", "1", "true"}:
                    if is_pedestrian:
                        self.outdoor_graph.add_edge(b, a, **attrs)
                    self.graph.add_edge(nb, na, coordinates=[list(pt_b), list(pt_a)], **attrs)

    def _build_pedestrian_bridges(self, bridges_data: dict[str, Any]) -> None:
        for bridge in bridges_data.get("bridges", []):
            if bridge.get("verification") != "verified":
                continue
            a = int(bridge["from_osm_node"])
            b = int(bridge["to_osm_node"])
            if a not in self.osm_nodes or b not in self.osm_nodes:
                continue
            pt_a, pt_b = self.osm_nodes[a], self.osm_nodes[b]
            dist = float(bridge.get("distance_m") or distance_m(pt_a, pt_b))
            na, nb = f"osm:{a}", f"osm:{b}"
            if na not in self.node_meta:
                self._add_node(na, kind="junction", coord=list(pt_a), floor="야외", osm_id=a)
            if nb not in self.node_meta:
                self._add_node(nb, kind="junction", coord=list(pt_b), floor="야외", osm_id=b)
            is_steps = bool(bridge.get("steps", False))
            attrs = {
                "weight": dist,
                "distance_m": dist,
                "type": bridge.get("type", "stairs" if is_steps else "walk"),
                "steps": is_steps,
                "step_free": bool(bridge.get("step_free", not is_steps)),
                "verification": "verified",
                "floor": "야외",
                "from_floor": "야외",
                "to_floor": "야외",
                "label": bridge.get("label", "검증된 야외 보행 연결"),
            }
            self.outdoor_graph.add_edge(a, b, **attrs)
            self.outdoor_graph.add_edge(b, a, **attrs)
            self.graph.add_edge(na, nb, coordinates=[list(pt_a), list(pt_b)], **attrs)
            self.graph.add_edge(nb, na, coordinates=[list(pt_b), list(pt_a)], **attrs)

    def _nearest_outdoor_junctions(
        self, point: tuple[float, float], *, max_dist_m: float = 45.0, limit: int = 2,
    ) -> list[tuple[float, str, tuple[float, float]]]:
        """기존 야외 보행망·도로·사용자 통로 접점 중 가까운 노드들을 찾습니다."""
        candidates: list[tuple[float, str, tuple[float, float]]] = []
        for nid, meta in self.node_meta.items():
            if meta.get("kind") != "junction":
                continue
            coord = tuple(meta["coord"])
            d = distance_m(point, (coord[0], coord[1]))
            if d <= max_dist_m:
                candidates.append((d, nid, (coord[0], coord[1])))
        candidates.sort(key=lambda item: item[0])
        return candidates[:limit]

    def apply_user_survey_points(self, records: list[dict[str, Any]]) -> None:
        """사용자가 지도에서 직접 찍은 출입구(지점)와 그린 보행로(통로)를 그래프에 반영합니다."""
        # 1단계: 사용자가 그린 통로(보행로/계단) 선을 먼저 그래프에 추가
        for rec in records:
            path = rec.get("path")
            if not isinstance(path, list) or len(path) < 2:
                continue
            rec_id = str(rec["id"])
            memo = str(rec.get("memo") or "사용자 보행로").strip()
            # 구름다리·연결다리는 고층 실내 연결이므로 1층 야외 보행망에 자동 스냅하지 않음
            if any(k in memo for k in ("구름다리", "연결다리")):
                continue
            is_steps = "계단" in memo
            seg_type = "stairs" if is_steps else "walk"

            prev_nid: str | None = None
            prev_pt: tuple[float, float] | None = None
            for idx, raw_pt in enumerate(path):
                pt = (float(raw_pt[0]), float(raw_pt[1]))
                nid = f"user:{rec_id}:{idx}"
                if nid not in self.node_meta:
                    self._add_node(nid, kind="junction", coord=list(pt), floor="야외", user_point_id=rec_id)
                if prev_nid is not None and prev_pt is not None:
                    d = distance_m(prev_pt, pt)
                    attrs = {
                        "weight": d,
                        "distance_m": d,
                        "type": seg_type,
                        "steps": is_steps,
                        "step_free": not is_steps,
                        "is_road_fallback": False,
                        "verification": "verified",
                        "floor": "야외",
                        "from_floor": "야외",
                        "to_floor": "야외",
                        "label": memo,
                    }
                    self.graph.add_edge(prev_nid, nid, coordinates=[list(prev_pt), list(pt)], **attrs)
                    self.graph.add_edge(nid, prev_nid, coordinates=[list(pt), list(prev_pt)], **attrs)

                # 시작·끝점은 45m 이내(중간 꺾임점은 20m 이내)의 기존 보행망/도로 접점과 자동 연결
                snap_limit = 45.0 if idx in (0, len(path) - 1) else 20.0
                for d, target_nid, target_pt in self._nearest_outdoor_junctions(pt, max_dist_m=snap_limit, limit=2):
                    if target_nid.startswith(f"user:{rec_id}:"):
                        continue
                    snap_attrs = {
                        "weight": d,
                        "distance_m": d,
                        "type": "walk",
                        "steps": False,
                        "step_free": True,
                        "is_road_fallback": False,
                        "verification": "verified",
                        "floor": "야외",
                        "from_floor": "야외",
                        "to_floor": "야외",
                        "label": f"{memo} 연결",
                    }
                    self.graph.add_edge(nid, target_nid, coordinates=[list(pt), list(target_pt)], **snap_attrs)
                    self.graph.add_edge(target_nid, nid, coordinates=[list(target_pt), list(pt)], **snap_attrs)

                # 시작·끝점이 건물(55m 이내, 메모에 이름이 있으면 75m 이내)과 가까우면 건물 출입구와 직접 연결
                if idx in (0, len(path) - 1):
                    near_bldgs = sorted(
                        (distance_m(pt, info["point"]), b_id)
                        for b_id, info in self.buildings.items()
                        if b_id not in BLOCKED_FACILITIES
                    )
                    for d_bldg, b_id in near_bldgs[:2]:
                        limit_m = 75.0 if self.buildings[b_id]["name"].split("(")[0] in memo else 50.0
                        if d_bldg > limit_m:
                            continue
                        bldg_node = f"bldg:{b_id}:1층"
                        if bldg_node not in self.node_meta:
                            continue
                        ent_out = {
                            "weight": d_bldg,
                            "distance_m": d_bldg,
                            "type": "entrance",
                            "steps": False,
                            "step_free": True,
                            "is_road_fallback": False,
                            "verification": "verified",
                            "anchor_type": "user_path_endpoint",
                            "building_id": b_id,
                            "floor": "1층",
                            "from_floor": "1층",
                            "to_floor": "야외",
                            "label": f"{self.buildings[b_id]['name']} 1층 출입구 ({memo})",
                        }
                        ent_in = {**ent_out, "from_floor": "야외", "to_floor": "1층"}
                        b_pt = list(self.buildings[b_id]["point"])
                        self.graph.add_edge(bldg_node, nid, coordinates=[b_pt, list(pt)], **ent_out)
                        self.graph.add_edge(nid, bldg_node, coordinates=[list(pt), b_pt], **ent_in)

                prev_nid, prev_pt = nid, pt

        # 1.5단계: 사용자 보행로 간 T자 갈림길·교차점 자동 연결 (다른 선분 중간에 18m 이내로 닿는 점)
        user_segments: list[tuple[str, str, str, tuple[float, float], tuple[float, float], dict[str, Any]]] = []
        for u, v, data in list(self.graph.edges(data=True)):
            if u.startswith("user:") and v.startswith("user:") and u < v:
                u_rec = u.split(":")[1]
                v_rec = v.split(":")[1]
                if u_rec == v_rec:
                    user_segments.append((
                        u_rec, u, v,
                        tuple(self.node_meta[u]["coord"]),
                        tuple(self.node_meta[v]["coord"]),
                        dict(data),
                    ))
        user_nodes = [
            (nid, meta["user_point_id"], tuple(meta["coord"]))
            for nid, meta in list(self.node_meta.items())
            if nid.startswith("user:") and "user_point_id" in meta
        ]
        tj_counter = 0
        for nid, rec_id, pt in user_nodes:
            for seg_rec, u, v, pa, pb, seg_data in user_segments:
                if seg_rec == rec_id:
                    continue
                proj, d_proj, t = _project_point_to_segment(pt, pa, pb)
                if 0.05 < t < 0.95 and d_proj <= 18.0:
                    tj_counter += 1
                    jnid = f"user_tj:{tj_counter}"
                    self._add_node(jnid, kind="junction", coord=list(proj), floor="야외")
                    for end_node, end_pt in ((u, pa), (v, pb)):
                        d_sub = distance_m(end_pt, proj)
                        sub_attrs = {**seg_data, "weight": d_sub, "distance_m": d_sub}
                        sub_attrs.pop("coordinates", None)
                        self.graph.add_edge(end_node, jnid, coordinates=[list(end_pt), list(proj)], **sub_attrs)
                        self.graph.add_edge(jnid, end_node, coordinates=[list(proj), list(end_pt)], **sub_attrs)
                    conn_attrs = {
                        "weight": d_proj,
                        "distance_m": d_proj,
                        "type": "walk",
                        "steps": False,
                        "step_free": True,
                        "is_road_fallback": False,
                        "verification": "verified",
                        "floor": "야외",
                        "from_floor": "야외",
                        "to_floor": "야외",
                        "label": "보행로 갈림길 연결",
                    }
                    self.graph.add_edge(nid, jnid, coordinates=[list(pt), list(proj)], **conn_attrs)
                    self.graph.add_edge(jnid, nid, coordinates=[list(proj), list(pt)], **conn_attrs)

        # 2단계: 사용자가 찍은 출입구(점)를 해당 건물 층 노드와 야외 보행망에 연결
        for rec in records:
            if rec.get("path"):
                continue
            pt = (float(rec["longitude"]), float(rec["latitude"]))
            memo = str(rec.get("memo") or "").strip()
            bid = next(
                (b_id for b_id, info in self.buildings.items() if info["name"] in memo),
                None,
            )
            if bid is None:
                nearest_bldg = min(
                    ((distance_m(pt, info["point"]), b_id) for b_id, info in self.buildings.items() if b_id not in BLOCKED_FACILITIES),
                    default=None,
                )
                if nearest_bldg and nearest_bldg[0] <= 100.0:
                    bid = nearest_bldg[1]
            if not bid or bid in BLOCKED_FACILITIES:
                continue

            floor_match = FLOOR_RE.search(memo)
            entrance_floor = floor_match.group(1) if floor_match else "1층"
            self.ensure_floor(bid, entrance_floor)
            bldg_node = f"bldg:{bid}:{entrance_floor}"

            for d, target_nid, target_pt in self._nearest_outdoor_junctions(pt, max_dist_m=80.0, limit=2):
                attrs_out = {
                    "weight": d,
                    "distance_m": d,
                    "type": "entrance",
                    "steps": False,
                    "step_free": True,
                    "is_road_fallback": False,
                    "verification": "verified",
                    "anchor_type": "user_entrance",
                    "building_id": bid,
                    "floor": entrance_floor,
                    "from_floor": entrance_floor,
                    "to_floor": "야외",
                    "label": f"{self.buildings[bid]['name']} {entrance_floor} 출입구 ({memo})",
                }
                attrs_in = {**attrs_out, "from_floor": "야외", "to_floor": entrance_floor}
                self.graph.add_edge(bldg_node, target_nid, coordinates=[list(pt), list(target_pt)], **attrs_out)
                self.graph.add_edge(target_nid, bldg_node, coordinates=[list(target_pt), list(pt)], **attrs_in)
                self.building_anchors.setdefault(bid, []).append({
                    "osm_node_id": target_nid,
                    "gap_m": round(d, 1),
                    "anchor_type": "user_entrance",
                    "floor": entrance_floor,
                })

    def _connect_entrance_to_osm(
        self,
        bid: str,
        bldg_point: tuple[float, float],
        osm_node_id: int,
        gap_m: float,
        anchor_type: str,
        entrance_floor: str = "1층",
    ) -> None:
        bldg_node = f"bldg:{bid}:{entrance_floor}"
        osm_node = f"osm:{osm_node_id}"
        osm_pt = self.osm_nodes[osm_node_id]

        # 출입구 접점 연결 (건물 층 허브 <-> 야외 보행망)
        is_road_anchor = anchor_type == "nearby_road"
        estimated = anchor_type not in {"osm_entrance", "survey_verified"}
        weight = gap_m * 2 + 10 if estimated else gap_m
        attrs_out = {
            "weight": weight * ROAD_FALLBACK_PENALTY if is_road_anchor else weight,
            "distance_m": gap_m,
            "type": "entrance",
            "steps": False,
            "step_free": anchor_type == "survey_verified",
            "is_road_fallback": is_road_anchor,
            "verification": "verified" if anchor_type in {"osm_entrance", "survey_verified"} else "nearby_anchor",
            "anchor_type": anchor_type,
            "building_id": bid,
            "floor": entrance_floor,
            "from_floor": entrance_floor,
            "to_floor": "야외",
            "label": f"{self.buildings[bid]['name']} {entrance_floor} 출입구",
        }
        attrs_in = {
            **attrs_out,
            "from_floor": "야외",
            "to_floor": entrance_floor,
        }
        # OSM 출입구 노드는 문 위치 자체이므로 건물 중심까지 가상의 선을 그리지 않습니다.
        inner = list(osm_pt) if anchor_type == "osm_entrance" else list(bldg_point)
        self.graph.add_edge(bldg_node, osm_node, coordinates=[inner, list(osm_pt)], **attrs_out)
        self.graph.add_edge(osm_node, bldg_node, coordinates=[list(osm_pt), inner], **attrs_in)

        self.building_anchors.setdefault(bid, []).append({
            "osm_node_id": osm_node_id,
            "gap_m": round(gap_m, 1),
            "anchor_type": anchor_type,
            "floor": entrance_floor,
        })

    def _build_building_nodes_and_entrances(self) -> None:
        self.elevator_by_bldg: dict[str, dict[str, Any]] = {}
        for ev in self.indoor_data.get("elevators", []):
            bid = ev.get("source_building_id") or self.name_to_id.get(ev.get("building", ""))
            if bid:
                self.elevator_by_bldg[bid] = ev

        for bid, info in self.buildings.items():
            if bid in BLOCKED_FACILITIES:
                self.building_anchors[bid] = []
                continue

            pt = info["point"]
            for fl in info["floors"]:
                node_id = f"bldg:{bid}:{fl}"
                self._add_node(node_id, kind="building_floor", building_id=bid, floor=fl, coord=list(pt))

            # 1) 출입구 조사 데이터(usable_as_route_node=True & entrance_point 존재) 우선 연결
            survey = self.survey_records.get(bid)
            if survey and survey.get("usable_as_route_node") and survey.get("entrance_point"):
                ep = survey["entrance_point"]
                ep_pt = (float(ep["longitude"]), float(ep["latitude"]))
                nearby = sorted(
                    (distance_m(ep_pt, self.osm_nodes[n]), n)
                    for n in self.outdoor_graph.nodes
                )
                if nearby and nearby[0][0] <= NETWORK_DISTANCE_LIMIT_M:
                    self._connect_entrance_to_osm(bid, ep_pt, nearby[0][1], nearby[0][0], "survey_verified")

            # 2) OSM에 명시된 건물 출입구 노드 연결
            if bid in self.osm_entrances:
                for osm_id in self.osm_entrances[bid]:
                    if osm_id in self.outdoor_graph:
                        self._connect_entrance_to_osm(bid, pt, osm_id, 0.0, "osm_entrance")

            # 3) 보조 접점(위치 추정): 45m 이내 보행 노드, 80m 이내 교내 도로 노드.
            #    확인된 출입구가 고립된 보행로에만 붙어 있는 건물도 출발·도착할 수 있게 하되,
            #    가중치를 높여 확인된 출입구를 먼저 쓰고, 경유 건물에서는 쓰지 않습니다.
            used = {a["osm_node_id"] for a in self.building_anchors.get(bid, [])}
            nearby = sorted(
                (distance_m(pt, self.osm_nodes[n]), n)
                for n in self.outdoor_graph.nodes if n not in used
            )
            for gap, osm_id in nearby[:3]:
                if gap <= NETWORK_DISTANCE_LIMIT_M:
                    self._connect_entrance_to_osm(bid, pt, osm_id, gap, "nearby_osm")
                    used.add(osm_id)
            road_nodes = sorted(
                (distance_m(pt, self.osm_nodes[meta["osm_id"]]), meta["osm_id"])
                for meta in self.node_meta.values()
                if meta.get("kind") == "junction" and "osm_id" in meta
                and meta["osm_id"] not in used and meta["osm_id"] not in self.outdoor_graph
            )
            for gap, osm_id in road_nodes[:2]:
                if gap <= ROAD_ANCHOR_LIMIT_M:
                    self._connect_entrance_to_osm(bid, pt, osm_id, gap, "nearby_road")
            self.building_anchors.setdefault(bid, [])

    def _build_indoor_connections(self, indoor_data: dict[str, Any]) -> None:
        for conn in indoor_data.get("connections", []):
            if conn.get("currently_open") is False:
                continue
            from_id = self.name_to_id.get(conn.get("from", ""))
            to_id = self.name_to_id.get(conn.get("to", ""))
            if not from_id or not to_id:
                continue
            if from_id in BLOCKED_FACILITIES or to_id in BLOCKED_FACILITIES:
                continue

            geom = conn.get("survey_geometry") or conn.get("geometry")
            coords = geom.get("coordinates") if isinstance(geom, dict) and geom.get("type") == "LineString" else None
            if not coords or len(coords) < 2:
                continue

            from_floor = conn.get("from_floor")
            to_floor = conn.get("to_floor")
            floor_estimated = False
            if not from_floor and not to_floor:
                continue
            if not to_floor:
                to_floor = from_floor if from_floor in self.buildings[to_id]["floors"] else "1층"
                floor_estimated = True
            elif not from_floor:
                from_floor = to_floor if to_floor in self.buildings[from_id]["floors"] else "1층"
                floor_estimated = True
            for bid, fl in ((from_id, from_floor), (to_id, to_floor)):
                nid = f"bldg:{bid}:{fl}"
                if nid not in self.node_meta:
                    self._add_node(
                        nid,
                        kind="building_floor",
                        building_id=bid,
                        floor=fl,
                        coord=list(self.buildings[bid]["point"]),
                    )

            dist = float(conn.get("distance_m") or _polyline_distance_m(coords))
            ver = conn.get("verification", "documented")
            kind = conn.get("kind", "연결통로")
            seg_type = "skybridge" if "구름다리" in kind or "교" in kind else "indoor_passage"
            na, nb = f"bldg:{from_id}:{from_floor}", f"bldg:{to_id}:{to_floor}"

            for u, v, f1, f2, line in (
                (na, nb, from_floor, to_floor, coords),
                (nb, na, to_floor, from_floor, list(reversed(coords))),
            ):
                self.graph.add_edge(
                    u, v,
                    weight=dist,
                    distance_m=dist,
                    type=seg_type,
                    steps=False,
                    step_free=conn.get("step_free") is True,
                    verification=ver,
                    floor=f1,
                    from_floor=f1,
                    to_floor=f2,
                    floor_estimated=floor_estimated,
                    coordinates=line,
                    label=(
                        f"{conn['from']} {from_floor} ↔ {conn['to']} "
                        f"{to_floor + ' (연결층 추정)' if floor_estimated else to_floor} ({kind})"
                    ),
                )

    def _filtered_view(
        self,
        *,
        step_free: bool,
        include_documented_indoor: bool,
        allow_road_fallback: bool = False,
        allow_indoor_links: bool = True,
        endpoint_ids: frozenset[str] = frozenset(),
    ) -> nx.DiGraph:
        def edge_ok(u: str, v: str) -> bool:
            data = self.graph[u][v]
            if step_free and data.get("step_free") is not True:
                return False
            if not include_documented_indoor and data.get("verification") == "documented":
                return False
            if not allow_indoor_links and data.get("type") in {"skybridge", "indoor_passage"} and data.get("floor") != "야외":
                return False
            if not allow_road_fallback and data.get("is_road_fallback") is True:
                return False
            # 위치를 추정한 출입구나 보행로 끝점 자동 출입구로 '들어가는' 것은 출발·도착 건물에서만 허용합니다.
            # (보행로가 끊긴 곳을 중간 건물로 불필요하게 경유하는 것을 막되, 구름다리 등 실내 연결로 건너온 건물에서 밖으로 나가는 것은 허용)
            if (
                data.get("type") == "entrance"
                and (data.get("verification") != "verified" or data.get("anchor_type") == "user_path_endpoint")
                and data.get("building_id") not in endpoint_ids
                and (u.startswith("osm:") or u.startswith("user:") or u.startswith("user_tj:"))
            ):
                return False
            return True

        return nx.subgraph_view(self.graph, filter_edge=edge_ok)

    def _candidate_floor_nodes(self, bid: str, floor: str | None) -> list[str]:
        if floor:
            nid = f"bldg:{bid}:{floor}"
            if nid in self.node_meta:
                return [nid]
        return [
            nid for nid, meta in self.node_meta.items()
            if meta.get("kind") == "building_floor" and meta.get("building_id") == bid
        ]

    def _search_best_path(
        self,
        start_nodes: list[str],
        end_nodes: set[str],
        *,
        step_free: bool,
        include_documented_indoor: bool,
        allow_road_fallback: bool,
        allow_indoor_links: bool = True,
        endpoint_ids: frozenset[str] = frozenset(),
        weight: Any = "weight",
    ) -> list[str] | None:
        view = self._filtered_view(
            step_free=step_free,
            include_documented_indoor=include_documented_indoor,
            allow_road_fallback=allow_road_fallback,
            allow_indoor_links=allow_indoor_links,
            endpoint_ids=endpoint_ids,
        )
        best: tuple[float, list[str]] | None = None
        for sn in start_nodes:
            if sn not in view:
                continue
            lengths, paths = nx.single_source_dijkstra(view, sn, weight=weight)
            for en in end_nodes:
                if en in lengths and (best is None or lengths[en] < best[0]):
                    best = (lengths[en], paths[en])
        return best[1] if best is not None else None

    def _build_route_result(
        self,
        node_path: list[str],
        *,
        start_floor: str | None = None,
        end_floor: str | None = None,
        label: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        edges = [self.graph[u][v] for u, v in zip(node_path, node_path[1:])]
        segments = []
        floor_transitions = []
        real_total_m = 0.0
        road_fallback_m = 0.0
        for edge in edges:
            d = float(edge["distance_m"])
            real_total_m += d
            if edge.get("is_road_fallback"):
                road_fallback_m += d
            segments.append({
                "type": edge["type"],
                "floor": edge["floor"],
                "from_floor": edge["from_floor"],
                "to_floor": edge["to_floor"],
                "distance_m": round(d, 1),
                "coordinates": edge["coordinates"],
                "verification": edge["verification"],
                "is_road_fallback": bool(edge.get("is_road_fallback", False)),
                "label": edge["label"],
            })
            indoor_link = edge["type"] in {"skybridge", "indoor_passage"} and edge["floor"] != "야외"
            floor_change = edge["type"] in {"stairs", "elevator"} and edge["floor"] != "야외"
            if indoor_link or floor_change:
                floor_transitions.append({
                    "point": edge["coordinates"][0],
                    "type": edge["type"],
                    "from_floor": edge["from_floor"],
                    "to_floor": edge["to_floor"],
                    "label": edge["label"],
                })

        directions, caveats = self._build_directions(edges, round(road_fallback_m))
        floor_changes = sum(1 for e in edges if e["type"] in {"stairs", "elevator"} and e["floor"] != "야외")
        route_key = hashlib.sha1("|".join(node_path).encode("utf-8")).hexdigest()[:12]
        is_step_free = all(e.get("step_free") is True for e in edges)
        has_stairs = any(e.get("steps") is True for e in edges)
        has_indoor_link = any(
            e["type"] in {"skybridge", "indoor_passage"} and e["floor"] != "야외"
            for e in edges
        )
        return {
            "status": "continuous",
            "route_key": route_key,
            "label": label or "추천 경로",
            "tags": list(tags or []),
            "step_free": is_step_free,
            "has_stairs": has_stairs,
            "has_indoor_link": has_indoor_link,
            "confidence": "estimated" if caveats else "verified",
            "distance_m": round(real_total_m),
            "walk_minutes": max(1, round(real_total_m / WALK_M_PER_MIN + floor_changes * FLOOR_CHANGE_MIN)),
            "used_road_fallback": road_fallback_m > 0,
            "road_fallback_m": round(road_fallback_m),
            "start_floor": edges[0]["from_floor"] if edges else start_floor,
            "end_floor": edges[-1]["to_floor"] if edges else end_floor,
            "directions": directions,
            "caveats": caveats,
            "segments": segments,
            "floor_transitions": floor_transitions,
            "partial_paths": [],
            "disconnected_reasons": [],
        }

    def find_routes(
        self,
        start_id: str,
        end_id: str,
        *,
        start_floor: str | None = None,
        end_floor: str | None = None,
        step_free: bool = False,
        include_documented_indoor: bool = False,
        allow_road_fallback: bool = True,
        max_routes: int = 4,
    ) -> list[dict[str, Any]]:
        """출발지부터 목적지까지 성격이 다른 다양한 연속 보행 경로를 최대 max_routes개 탐색합니다."""
        if (
            start_id in BLOCKED_FACILITIES
            or end_id in BLOCKED_FACILITIES
            or start_id not in self.buildings
            or end_id not in self.buildings
            or (start_id == end_id and (not start_floor or not end_floor or start_floor == end_floor))
        ):
            return []

        self.ensure_floor(start_id, start_floor)
        self.ensure_floor(end_id, end_floor)
        start_nodes = self._candidate_floor_nodes(start_id, start_floor)
        end_nodes = set(self._candidate_floor_nodes(end_id, end_floor))
        endpoints = frozenset({start_id, end_id})

        def _search(sf: bool, weight: Any = "weight", *, allow_indoor_links: bool = True) -> list[str] | None:
            path = self._search_best_path(
                start_nodes, end_nodes,
                step_free=sf,
                include_documented_indoor=include_documented_indoor,
                allow_road_fallback=False,
                allow_indoor_links=allow_indoor_links,
                endpoint_ids=endpoints,
                weight=weight,
            )
            if path is None and allow_road_fallback:
                path = self._search_best_path(
                    start_nodes, end_nodes,
                    step_free=sf,
                    include_documented_indoor=include_documented_indoor,
                    allow_road_fallback=True,
                    allow_indoor_links=allow_indoor_links,
                    endpoint_ids=endpoints,
                    weight=weight,
                )
            return path

        def _core_edges(path: list[str]) -> set[tuple[str, str]]:
            return {
                (u, v) for u, v in zip(path, path[1:])
                if self.graph[u][v].get("type") != "entrance"
            }

        def _jaccard(a: set[tuple[str, str]], b: set[tuple[str, str]]) -> float:
            if not a and not b:
                return 1.0
            union = a | b
            return len(a & b) / len(union) if union else 1.0

        selected_paths: list[tuple[list[str], set[tuple[str, str]], str, list[str]]] = []
        seen_keys: set[tuple[str, ...]] = set()
        base_distance: float | None = None

        def _try_add(path: list[str] | None, label: str, tags: list[str], *, require_diverse: bool = False) -> bool:
            nonlocal base_distance
            if not path or len(path) < 2:
                return False
            key = tuple(path)
            if key in seen_keys:
                return False
            core = _core_edges(path)
            dist = sum(float(self.graph[u][v]["distance_m"]) for u, v in zip(path, path[1:]))
            if base_distance is not None and require_diverse:
                if dist > base_distance * 1.85 + 80.0:
                    return False
                if any(_jaccard(core, prev_core) >= 0.72 for _, prev_core, _, _ in selected_paths):
                    return False
            seen_keys.add(key)
            if base_distance is None:
                base_distance = dist
            selected_paths.append((path, core, label, tags))
            return True

        # 1. 최단 경로
        shortest = _search(step_free)
        if not _try_add(shortest, "최단 경로", ["최단"]):
            return []

        # 2. 야외 보행로 전용 경로 (구름다리·실내 연결통로를 타지 않고 1층/지상 출입구로 이동)
        if len(selected_paths) < max_routes:
            outdoor_path = _search(step_free, allow_indoor_links=False)
            _try_add(outdoor_path, "야외 보행로 경로", ["야외위주"])

        # 3. 무계단 경로 (기본 모드가 무계단이 아닌 경우)
        if not step_free and len(selected_paths) < max_routes:
            sf_path = _search(True)
            _try_add(sf_path, "무계단 경로", ["무계단"])

        # 4. 실내·연결통로 우선 경로
        if include_documented_indoor and len(selected_paths) < max_routes:
            def indoor_weight(_u: str, _v: str, data: dict[str, Any]) -> float:
                w = float(data.get("weight", 1.0))
                if data.get("type") in {"skybridge", "indoor_passage", "elevator"} and data.get("floor") != "야외":
                    return w * 0.35
                if data.get("floor") == "야외":
                    return w * 1.35
                return w

            indoor_path = _search(step_free, weight=indoor_weight)
            _try_add(indoor_path, "실내·연결통로 우선", ["실내연결"])

        # 5. 반복 페널티 기반 대안 경로 탐색
        alt_index = 1
        penalized: dict[tuple[str, str], float] = {}
        for attempt in range(max_routes * 2):
            if len(selected_paths) >= max_routes:
                break
            for _, core, _, _ in selected_paths:
                for edge_pair in core:
                    penalized[edge_pair] = penalized.get(edge_pair, 1.0) * 2.2

            def penalty_weight(u: str, v: str, data: dict[str, Any]) -> float:
                w = float(data.get("weight", 1.0))
                factor = penalized.get((u, v), 1.0)
                return w * factor

            alt_path = _search(step_free, weight=penalty_weight)
            if _try_add(alt_path, f"대안 경로 {alt_index}", ["대안"], require_diverse=True):
                alt_index += 1
            elif attempt >= 2:
                break

        results: list[dict[str, Any]] = []
        for path, _, label, tags in selected_paths[:max_routes]:
            res = self._build_route_result(
                path, start_floor=start_floor, end_floor=end_floor, label=label, tags=tags,
            )
            if res["step_free"] and "무계단" not in res["tags"]:
                res["tags"].append("무계단")
            if res["has_indoor_link"] and "실내연결" not in res["tags"]:
                res["tags"].append("실내연결")
            results.append(res)
        return results

    def find_route(
        self,
        start_id: str,
        end_id: str,
        *,
        start_floor: str | None = None,
        end_floor: str | None = None,
        step_free: bool = False,
        include_documented_indoor: bool = False,
        allow_road_fallback: bool = True,
    ) -> dict[str, Any]:
        if start_id in BLOCKED_FACILITIES or end_id in BLOCKED_FACILITIES:
            return {
                "status": "none",
                "distance_m": None,
                "used_road_fallback": False,
                "road_fallback_m": 0,
                "segments": [],
                "floor_transitions": [],
                "partial_paths": [],
                "disconnected_reasons": ["blocked_facility"],
            }
        if start_id not in self.buildings or end_id not in self.buildings:
            return {
                "status": "none",
                "distance_m": None,
                "used_road_fallback": False,
                "road_fallback_m": 0,
                "segments": [],
                "floor_transitions": [],
                "partial_paths": [],
                "disconnected_reasons": ["unknown_building"],
            }
        if start_id == end_id and (not start_floor or not end_floor or start_floor == end_floor):
            return {
                "status": "same_building",
                "distance_m": 0,
                "used_road_fallback": False,
                "road_fallback_m": 0,
                "segments": [],
                "floor_transitions": [],
                "partial_paths": [],
                "disconnected_reasons": [],
            }

        self.ensure_floor(start_id, start_floor)
        self.ensure_floor(end_id, end_floor)
        start_nodes = self._candidate_floor_nodes(start_id, start_floor)
        end_nodes = set(self._candidate_floor_nodes(end_id, end_floor))

        endpoints = frozenset({start_id, end_id})
        # 1단계: 보행 전용로·실내통로 우선 탐색
        node_path = self._search_best_path(
            start_nodes, end_nodes,
            step_free=step_free,
            include_documented_indoor=include_documented_indoor,
            allow_road_fallback=False,
            endpoint_ids=endpoints,
        )
        # 2단계: 보행 전용로가 끊긴 경우에만 교내 도로(가중치 페널티) 허용
        if node_path is None and allow_road_fallback:
            node_path = self._search_best_path(
                start_nodes, end_nodes,
                step_free=step_free,
                include_documented_indoor=include_documented_indoor,
                allow_road_fallback=True,
                endpoint_ids=endpoints,
            )

        if node_path is not None:
            return self._build_route_result(
                node_path,
                start_floor=start_floor,
                end_floor=end_floor,
                label="최단 경로",
                tags=["최단"],
            )

        # 연속 경로 없음 → 끊긴 원인 및 일부 구간(partial) 판별
        reasons = []
        start_anchors = self.building_anchors.get(start_id, [])
        end_anchors = self.building_anchors.get(end_id, [])
        if not start_anchors:
            reasons.append(f"missing_entrance:{start_id}")
        if not end_anchors:
            reasons.append(f"missing_entrance:{end_id}")
        if start_anchors and end_anchors:
            reasons.append("disconnected_network_components")

        partial_paths = self._partial_sections(start_id, end_id)
        return {
            "status": "partial" if partial_paths else "none",
            "distance_m": None,  # 일부만 연결된 경우 전체 최단거리로 표시하지 않음
            "used_road_fallback": False,
            "road_fallback_m": 0,
            "segments": [],
            "floor_transitions": [],
            "partial_paths": partial_paths,
            "disconnected_reasons": reasons,
        }

    def _outdoor_kind(self, edge: dict[str, Any]) -> str | None:
        if edge["floor"] != "야외" or edge["type"] == "entrance":
            return None
        if edge.get("is_road_fallback"):
            return "campus_road"
        if edge.get("steps"):
            return "outdoor_stairs"
        if edge["type"] == "skybridge":
            return "outdoor_bridge"
        return "walk"

    def _build_directions(
        self, edges: list[dict[str, Any]], road_fallback_m: int,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """세부 구간을 사람이 읽는 안내 단계로 묶고, 추정이 섞인 부분을 caveats로 모읍니다."""
        steps: list[dict[str, Any]] = []
        caveats: list[str] = []

        def note(text: str) -> None:
            if text not in caveats:
                caveats.append(text)

        def push(kind: str, text: str, coords: list[list[float]], dist: float, verified: bool) -> None:
            steps.append({
                "kind": kind, "text": text, "distance_m": round(dist),
                "coordinates": coords, "verified": verified,
            })

        i = 0
        while i < len(edges):
            edge = edges[i]
            etype = edge["type"]
            bid = edge.get("building_id")
            bname = self.buildings[bid]["name"] if bid in self.buildings else ""

            if etype == "entrance":
                leaving = edge["to_floor"] == "야외"
                floor = edge["from_floor"] if leaving else edge["to_floor"]
                verified = edge["verification"] == "verified"
                text = f"{bname} {floor} 출입구로 {'나가기' if leaving else '들어가기'}"
                if not verified:
                    gap = round(edge["distance_m"])
                    text += f" (출입구 위치 추정 · 보행로까지 약 {gap}m)" if gap else " (출입구 위치 추정)"
                    note(f"{bname} 출입구 위치가 지도에 없어 건물 위치 기준으로 연결했어요.")
                push("entrance", text, edge["coordinates"], edge["distance_m"], verified)
                i += 1
                continue

            if etype in {"stairs", "elevator"} and edge["floor"] != "야외":
                j = i
                while (
                    j + 1 < len(edges)
                    and edges[j + 1]["type"] == etype
                    and edges[j + 1]["floor"] != "야외"
                    and edges[j + 1].get("building_id") == bid
                ):
                    j += 1
                start_f, end_f = edge["from_floor"], edges[j]["to_floor"]
                means = "승강기로" if etype == "elevator" else "계단으로"
                text = f"{bname} 안에서 {means} {start_f} → {end_f} 이동"
                verified = etype == "elevator"
                if not verified:
                    note(f"{bname} 내부 계단 위치는 자료가 없어 추정이에요.")
                push(etype, text, edge["coordinates"], sum(e["distance_m"] for e in edges[i:j + 1]), verified)
                i = j + 1
                continue

            if etype in {"skybridge", "indoor_passage"} and edge["floor"] != "야외":
                verified = edge["verification"] == "verified"
                text = edge["label"] + (" · 현재 개방 여부 확인 필요" if not verified else "")
                if not verified:
                    note(f"{edge['label']}은 학교 자료 기준이며 현재 개방 여부는 확인이 필요해요.")
                push(etype, text, edge["coordinates"], edge["distance_m"], verified)
                i += 1
                continue

            kind = self._outdoor_kind(edge)
            j = i
            while j + 1 < len(edges) and self._outdoor_kind(edges[j + 1]) == kind:
                j += 1
            coords: list[list[float]] = []
            for e in edges[i:j + 1]:
                for pt in e["coordinates"]:
                    if not coords or coords[-1] != pt:
                        coords.append(pt)
            dist = sum(e["distance_m"] for e in edges[i:j + 1])
            text = {
                "walk": f"보행로 따라 약 {round(dist)}m",
                "outdoor_stairs": f"야외 계단 이용 (약 {round(dist)}m)",
                "outdoor_bridge": f"교내 다리 건너기 (약 {round(dist)}m)",
                "campus_road": f"교내 도로 따라 약 {round(dist)}m (보행로 없음 · 차량 주의)",
            }.get(kind or "walk", f"약 {round(dist)}m 이동")
            push(kind or "walk", text, coords, dist, kind != "campus_road")
            i = j + 1

        if road_fallback_m:
            note(f"보행로가 끊긴 {road_fallback_m}m 구간은 교내 도로를 이용해요.")
        return steps, caveats

    def _partial_sections(self, start_id: str, end_id: str) -> list[list[list[float]]]:
        sections: list[list[list[float]]] = []
        start_pt = self.buildings[start_id]["point"]
        end_pt = self.buildings[end_id]["point"]
        for bid, target_pt, reverse in ((start_id, end_pt, False), (end_id, start_pt, True)):
            anchors = self.building_anchors.get(bid, [])
            if not anchors:
                continue
            osm_node = anchors[0]["osm_node_id"]
            g = self.outdoor_graph.reverse(copy=False) if reverse else self.outdoor_graph
            if osm_node not in g:
                continue
            lengths, paths = nx.single_source_dijkstra(g, osm_node, weight="weight")
            initial_gap = distance_m(self.osm_nodes[osm_node], target_pt)
            candidates = [
                (distance_m(self.osm_nodes[other], target_pt) + 0.2 * length, other)
                for other, length in lengths.items()
                if length >= 10 and distance_m(self.osm_nodes[other], target_pt) < initial_gap - 10
            ]
            if candidates:
                path = paths[min(candidates)[1]]
                ordered = path[::-1] if reverse else path
                sections.append([list(self.osm_nodes[n]) for n in ordered])
        return sections

    def audit_coverage(self, *, include_documented_indoor: bool = False) -> dict[str, Any]:
        """전체 등록 건물 쌍의 연결 상태를 검사하고 우선 보완 대상을 계산합니다."""
        active_ids = [bid for bid in self.buildings if bid not in BLOCKED_FACILITIES]
        blocked_ids = [bid for bid in self.buildings if bid in BLOCKED_FACILITIES]

        counts = Counter({"continuous": 0, "partial": 0, "none": 0})
        disconnected_buildings: list[dict[str, Any]] = []
        reason_counts: Counter[str] = Counter()
        building_fail_pairs: Counter[str] = Counter()

        # 건물별 야외 컴포넌트 확인
        undirected_outdoor = self.outdoor_graph.to_undirected()
        components = sorted(nx.connected_components(undirected_outdoor), key=len, reverse=True)
        node_to_comp = {n: idx for idx, comp in enumerate(components) for n in comp}

        for bid in active_ids:
            anchors = self.building_anchors.get(bid, [])
            if not anchors:
                disconnected_buildings.append({
                    "building_id": bid,
                    "name": self.buildings[bid]["name"],
                    "reason": "no_osm_anchor_within_45m",
                    "component_id": None,
                })
            else:
                comp_ids = sorted(
                    {node_to_comp[a["osm_node_id"]] for a in anchors if a["osm_node_id"] in node_to_comp}
                )
                if 0 not in comp_ids:
                    disconnected_buildings.append({
                        "building_id": bid,
                        "name": self.buildings[bid]["name"],
                        "reason": "isolated_osm_component",
                        "component_id": comp_ids[0] if comp_ids else None,
                    })

        total_pairs = 0
        verified_pairs = 0
        caveat_counts: Counter[str] = Counter()
        for i, a in enumerate(active_ids):
            for b in active_ids[i + 1:]:
                total_pairs += 1
                res = self.find_route(
                    a, b,
                    include_documented_indoor=include_documented_indoor,
                )
                status = res["status"]
                counts[status] += 1
                if status == "continuous":
                    if res.get("confidence") == "verified":
                        verified_pairs += 1
                    for caveat in res.get("caveats", []):
                        caveat_counts[caveat] += 1
                if status != "continuous":
                    building_fail_pairs[a] += 1
                    building_fail_pairs[b] += 1
                    for r in res["disconnected_reasons"]:
                        reason_counts[r] += 1

        # 우선 보완 순위: 연결 실패 쌍에 가장 많이 등장하는 건물/접점 순
        priority_fixes = [
            {
                "building_id": bid,
                "name": self.buildings[bid]["name"],
                "failed_pairs": fail_cnt,
                "has_anchor": bool(self.building_anchors.get(bid)),
                "anchor_types": sorted({a["anchor_type"] for a in self.building_anchors.get(bid, [])}),
            }
            for bid, fail_cnt in building_fail_pairs.most_common(15)
        ]

        return {
            "total_buildings": len(self.buildings),
            "active_buildings": len(active_ids),
            "blocked_buildings": blocked_ids,
            "total_pairs": total_pairs,
            "summary": dict(counts),
            "continuous_ratio": round(counts["continuous"] / total_pairs, 4) if total_pairs else 0.0,
            "verified_continuous": verified_pairs,
            "verified_ratio": round(verified_pairs / total_pairs, 4) if total_pairs else 0.0,
            "estimate_hotspots": [
                {"caveat": text, "pairs": n} for text, n in caveat_counts.most_common(15)
            ],
            "osm_component_count": len(components),
            "main_component_nodes": len(components[0]) if components else 0,
            "disconnected_buildings": disconnected_buildings,
            "top_priority_fixes": priority_fixes,
            "reason_counts": dict(reason_counts.most_common(20)),
        }


def load_unified_graph(data_dir: Path | None = None) -> UnifiedCampusGraph:
    root = data_dir or (Path(__file__).resolve().parents[2] / "data")
    snapshot = json.loads((root / "campus_map_snapshot.json").read_text(encoding="utf-8"))
    osm = json.loads((root / "campus_osm.json").read_text(encoding="utf-8"))
    indoor = json.loads((root / "indoor_access.json").read_text(encoding="utf-8"))
    survey_path = root / "campus_access_survey.json"
    survey = json.loads(survey_path.read_text(encoding="utf-8")) if survey_path.exists() else None
    bridges_path = root / "campus_pedestrian_bridges.json"
    bridges = json.loads(bridges_path.read_text(encoding="utf-8")) if bridges_path.exists() else None
    user_paths_file = root / "campus_user_paths.json"
    user_points = (
        json.loads(user_paths_file.read_text(encoding="utf-8")).get("records", [])
        if user_paths_file.exists()
        else None
    )
    return UnifiedCampusGraph(snapshot, osm, indoor, survey, bridges, user_points)
