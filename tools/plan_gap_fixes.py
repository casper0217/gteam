"""커버리지 리포트를 바탕으로 끊긴 출입구·고립 컴포넌트 보완 대상과 로드뷰/항공뷰 확인 링크를 생성합니다."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import networkx as nx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dongguk_guide.osm_walk import distance_m
from dongguk_guide.unified_graph import load_unified_graph


def _load_intel_entrances() -> dict[str, dict[str, Any]]:
    intel_path = ROOT / "data" / "campus_intelligence.json"
    if not intel_path.exists():
        return {}
    data = json.loads(intel_path.read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for b in data.get("buildings", []):
        tmap = (b.get("external") or {}).get("tmap_poi") or {}
        if tmap.get("front_lat") and tmap.get("front_lng"):
            out[b["id"]] = {
                "front_lat": float(tmap["front_lat"]),
                "front_lng": float(tmap["front_lng"]),
                "name": tmap.get("name"),
            }
    return out


def analyze_gaps(top_n: int = 5) -> dict[str, Any]:
    ug = load_unified_graph(ROOT / "data")
    report = ug.audit_coverage()
    intel_entrances = _load_intel_entrances()

    # 1. 건물별 최단 OSM 노드 거리 및 TMAP 출입구 후보
    building_gaps = []
    for item in report["top_priority_fixes"][:top_n]:
        bid = item["building_id"]
        info = ug.buildings[bid]
        lng, lat = info["point"]
        nearest = min(
            (distance_m((lng, lat), ug.osm_nodes[n]), n)
            for n in ug.outdoor_graph.nodes
        )
        nearest_dist, nearest_node = nearest
        n_lng, n_lat = ug.osm_nodes[nearest_node]
        building_gaps.append({
            "building_id": bid,
            "name": info["name"],
            "failed_pairs": item["failed_pairs"],
            "has_anchor": item["has_anchor"],
            "building_point": {"lat": round(lat, 6), "lng": round(lng, 6)},
            "nearest_osm_node": nearest_node,
            "nearest_osm_distance_m": round(nearest_dist, 1),
            "nearest_osm_point": {"lat": round(n_lat, 6), "lng": round(n_lng, 6)},
            "tmap_front_entrance": intel_entrances.get(bid),
            "kakao_roadview_url": f"https://map.kakao.com/link/roadview/{lat},{lng}",
            "kakao_map_url": f"https://map.kakao.com/link/map/{info['name']},{lat},{lng}",
        })

    # 2. 고립된 OSM 보행망 컴포넌트 간 최단 연결 후보 (컴포넌트 1~N -> 주 컴포넌트 0)
    undirected = ug.outdoor_graph.to_undirected()
    components = sorted(nx.connected_components(undirected), key=len, reverse=True)
    node_to_comp = {n: idx for idx, comp in enumerate(components) for n in comp}
    comp_buildings: dict[int, list[str]] = {}
    for bid, anchors in ug.building_anchors.items():
        if not anchors:
            continue
        cid = node_to_comp.get(anchors[0]["osm_node_id"])
        if cid is not None:
            comp_buildings.setdefault(cid, []).append(f"{bid} {ug.buildings[bid]['name']}")

    main_comp = components[0] if components else set()
    component_bridges = []
    for cid, comp in enumerate(components[1:], start=1):
        bldgs = comp_buildings.get(cid, [])
        if not bldgs:
            continue
        best: tuple[float, int, int] | None = None
        for u in comp:
            pu = ug.osm_nodes[u]
            for v in main_comp:
                d = distance_m(pu, ug.osm_nodes[v])
                if best is None or d < best[0]:
                    best = (d, u, v)
        if best:
            gap_m, u, v = best
            ulng, ulat = ug.osm_nodes[u]
            vlng, vlat = ug.osm_nodes[v]
            mid_lat = (ulat + vlat) / 2
            mid_lng = (ulng + vlng) / 2
            component_bridges.append({
                "component_id": cid,
                "buildings_in_component": bldgs,
                "building_count": len(bldgs),
                "gap_m": round(gap_m, 1),
                "from_osm_node": u,
                "to_main_osm_node": v,
                "line_coordinates": [[round(ulng, 6), round(ulat, 6)], [round(vlng, 6), round(vlat, 6)]],
                "midpoint_roadview_url": f"https://map.kakao.com/link/roadview/{mid_lat:.6f},{mid_lng:.6f}",
            })

    component_bridges.sort(key=lambda x: (-x["building_count"], x["gap_m"]))

    return {
        "continuous_ratio": report["continuous_ratio"],
        "building_gaps": building_gaps,
        "component_bridges": component_bridges[:top_n],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="끊긴 출입구·보행 구간 우선 보완 계획 출력")
    parser.add_argument("--top", type=int, default=5, help="출력할 상위 항목 수")
    parser.add_argument("--json", action="store_true", help="JSON 형식으로 출력")
    args = parser.parse_args()

    result = analyze_gaps(top_n=args.top)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    print(f"=== 우선 보완 대상 분석 (현재 연속 경로율 {result['continuous_ratio'] * 100:.1f}%) ===")
    print("\n[1. 우선 보완 건물 출입구 TOP 5]")
    for i, g in enumerate(result["building_gaps"], start=1):
        tmap_str = (
            f"TMAP 출입구 후보=({g['tmap_front_entrance']['front_lat']}, {g['tmap_front_entrance']['front_lng']})"
            if g["tmap_front_entrance"]
            else "TMAP 출입구 후보 없음"
        )
        print(
            f"  {i}. {g['building_id']} {g['name']} (실패 쌍 {g['failed_pairs']}건, "
            f"최근접 OSM 보행노드 {g['nearest_osm_distance_m']}m)"
        )
        print(f"     - {tmap_str}")
        print(f"     - 로드뷰: {g['kakao_roadview_url']}")

    print("\n[2. 고립 OSM 보행망 컴포넌트 연결 후보 TOP 5 (한 구간만 이어도 다수 건물 동시 개통)]")
    for i, b in enumerate(result["component_bridges"], start=1):
        print(
            f"  {i}. 컴포넌트 #{b['component_id']} ({b['building_count']}개 건물: {', '.join(b['buildings_in_component'])})"
        )
        print(
            f"     - 주 보행망까지 최단 간격: {b['gap_m']}m "
            f"(OSM {b['from_osm_node']} ↔ {b['to_main_osm_node']})"
        )
        print(f"     - 중간지점 로드뷰: {b['midpoint_roadview_url']}")


if __name__ == "__main__":
    main()
