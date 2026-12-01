"""전체 등록 건물 쌍의 보행 경로 커버리지와 끊긴 접점, 우선 보완 순위를 출력합니다."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dongguk_guide.unified_graph import load_unified_graph


def main() -> None:
    parser = argparse.ArgumentParser(description="동국대 캠퍼스 통합 보행망 커버리지 검사")
    parser.add_argument(
        "--include-documented-indoor",
        action="store_true",
        help="문서로만 확인된(survey_geometry 보유) 실내 연결통로도 포함해 시뮬레이션합니다.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="결과를 JSON으로 출력합니다.",
    )
    args = parser.parse_args()

    graph = load_unified_graph(ROOT / "data")
    report = graph.audit_coverage(include_documented_indoor=args.include_documented_indoor)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    s = report["summary"]
    print("=== 동국대 서울캠퍼스 통합 보행망 커버리지 리포트 ===")
    print(
        f"등록 건물: {report['total_buildings']}개 "
        f"(탐색 대상 {report['active_buildings']}개, 출입제한 제외 {len(report['blocked_buildings'])}개: {report['blocked_buildings']})"
    )
    print(
        f"전체 건물 쌍: {report['total_pairs']}쌍 | "
        f"연속 경로: {s['continuous']} ({report['continuous_ratio'] * 100:.1f}%) | "
        f"일부 구간만: {s['partial']} | "
        f"경로 없음: {s['none']}"
    )
    print(
        f"OSM 보행망 컴포넌트: {report['osm_component_count']}개 "
        f"(주 컴포넌트 노드 {report['main_component_nodes']}개)"
    )

    print("\n[끊긴 건물 / 고립 접점]")
    if not report["disconnected_buildings"]:
        print("  없음")
    else:
        for item in report["disconnected_buildings"]:
            print(
                f"  - {item['building_id']} {item['name']}: "
                f"{item['reason']} (component={item['component_id']})"
            )

    print("\n[우선 보완 순위 (연결 실패 쌍이 많은 순)]")
    for rank, item in enumerate(report["top_priority_fixes"], start=1):
        anchor_desc = ", ".join(item["anchor_types"]) if item["anchor_types"] else "출입구 접점 없음"
        print(
            f"  {rank:2d}. {item['building_id']} {item['name']} — "
            f"실패 쌍 {item['failed_pairs']}건 ({anchor_desc})"
        )


if __name__ == "__main__":
    main()
