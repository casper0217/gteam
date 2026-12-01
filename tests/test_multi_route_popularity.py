"""다중 경로 탐색(find_routes) 및 인기순 정렬(/route/select) 테스트."""

from pathlib import Path

from dongguk_guide import app as app_module
from dongguk_guide.unified_graph import load_unified_graph


def test_find_routes_returns_multiple_diverse_routes():
    graph = load_unified_graph()
    start_id = graph.name_to_id["명진관"]
    end_id = graph.name_to_id["중앙도서관"]

    routes = graph.find_routes(
        start_id,
        end_id,
        include_documented_indoor=True,
        allow_road_fallback=True,
        max_routes=4,
    )
    assert len(routes) >= 2
    keys = [r["route_key"] for r in routes]
    assert len(keys) == len(set(keys))
    for r in routes:
        assert r["status"] == "continuous"
        assert r["distance_m"] > 0
        assert r["directions"]
        assert r["label"]


def test_route_select_ranks_popular_route_first(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(app_module, "ROUTE_SELECTIONS_DB_PATH", tmp_path / "route_selections.sqlite3")
    start_id = app_module.SNAPSHOT_BY_NAME["명진관"]["id"]
    end_id = app_module.SNAPSHOT_BY_NAME["중앙도서관"]["id"]

    body = app_module.route_search(start_id, end_id)
    routes = body.get("unified_routes") or []
    assert len(routes) >= 2
    second = routes[1]
    assert second["selection_count"] == 0

    for expected in (1, 2):
        sel = app_module.select_route(
            app_module.RouteSelectRequest(
                start_building_id=second["start_building_id"],
                end_building_id=second["end_building_id"],
                route_key=second["route_key"],
            )
        )
        assert sel["status"] == "ok"
        assert sel["selection_count"] == expected

    body_after = app_module.route_search(start_id, end_id)
    ranked = body_after["unified_routes"]
    assert ranked[0]["route_key"] == second["route_key"]
    assert ranked[0]["selection_count"] == 2
    assert ranked[0]["is_popular"] is True
    assert "인기 추천" in ranked[0]["tags"]
    assert body_after["unified_route"]["route_key"] == second["route_key"]
