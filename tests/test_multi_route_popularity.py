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


def test_nearest_facility_includes_walking_distance_and_surrounding_options():
    same_bldg = app_module.ask(app_module.Question(query="내가 학술관 2층인데 프린터 하고싶어"))
    assert same_bldg["facilities"]
    assert same_bldg["facilities"][0]["building_name"] == "학술관"
    assert same_bldg.get("nearby_facilities")
    assert all(f["walk_distance_m"] > 0 for f in same_bldg["nearby_facilities"])

    other_bldg = app_module.ask(app_module.Question(query="내가 학술관 2층인데 카페 가고싶어"))
    assert len(other_bldg["facilities"]) >= 2
    distances = [f["walk_distance_m"] for f in other_bldg["facilities"]]
    assert distances == sorted(distances)
    assert other_bldg["route"] is not None


def test_chatbot_menu_query_uses_menus_module(monkeypatch):
    def fake_menu(card_id: str):
        if card_id == "F90":
            return {
                "kind": "text",
                "restaurant": "상록원1층식당(솥앤누들)",
                "period": "2026.12.01 ~ 2026.12.05",
                "source_url": "https://dgucoop.dongguk.edu",
                "today_meals": [{"corner": "솥밥", "time": "중식", "items": ["제육덮밥"]}],
            }
        return None

    monkeypatch.setattr(app_module.menus, "menu_for_card", fake_menu)
    res = app_module.ask(app_module.Question(query="상록원 1층 식단 뭐야?"))
    assert res["menus"]
    assert res["menus"][0]["restaurant"] == "상록원1층식당(솥앤누들)"
    assert "제육덮밥" in res["message"]


def test_low_floor_haksul_offers_both_skybridge_and_ground_outdoor_routes():
    graph = load_unified_graph()
    haksul = graph.name_to_id["학술관"]
    biz = graph.name_to_id["경영관"]

    for floor in ("1층", "2층"):
        routes = graph.find_routes(
            haksul, biz, start_floor=floor, include_documented_indoor=True, max_routes=4,
        )
        assert any(r["has_indoor_link"] is True for r in routes)
        assert any(r["has_indoor_link"] is False for r in routes)


def test_demo_stage_evolution_initial_to_optimized():
    haksul = app_module.SNAPSHOT_BY_NAME["학술관"]["id"]
    social = app_module.SNAPSHOT_BY_NAME["사회과학관"]["id"]
    try:
        init_info = app_module.set_demo_stage(app_module.DemoStageRequest(stage="initial"))
        assert init_info["user_paths_count"] == 0
        r_init = app_module.route_search(haksul, social, start_floor="1층")
        init_top = r_init["unified_routes"][0]
        assert init_top["selection_count"] == 0
        assert init_top["distance_m"] > 100

        opt_info = app_module.set_demo_stage(app_module.DemoStageRequest(stage="optimized"))
        assert opt_info["user_paths_count"] >= 25
        r_opt = app_module.route_search(haksul, social, start_floor="1층")
        opt_top = r_opt["unified_routes"][0]
        assert opt_top["distance_m"] < init_top["distance_m"]
        assert opt_top["selection_count"] == 128
        assert opt_top["is_popular"] is True
    finally:
        app_module.set_demo_stage(app_module.DemoStageRequest(stage="normal"))

