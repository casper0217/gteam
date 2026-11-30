from dongguk_guide import app as guide_app


def test_passage_building_ids_exist():
    building_ids = {b["id"] for b in guide_app.snapshot["buildings"]}
    for passage in guide_app.passages["passages"]:
        assert len(passage["waypoints"]) >= 2
        for point in passage["waypoints"]:
            assert point["place"] and point["text"]
            assert point["building_id"] is None or point["building_id"] in building_ids


def test_floor_guide_covers_floor_changes_between_buildings():
    guide = guide_app.floor_guide("B28", "B24")
    assert guide["steps"][0] == "혜화관 1층 로비에서 출발합니다."
    assert any("4층" in step for step in guide["steps"])
    assert any("구름다리" in step for step in guide["steps"])
    assert "법학관으로 들어갑니다" in guide["steps"][-1]

    library = guide_app.floor_guide("B51", "B46")
    assert any("9층" in step for step in library["steps"])


def test_floor_guide_only_follows_recorded_direction():
    assert guide_app.floor_guide("B24", "B28") is None
    assert guide_app.floor_guide("B33", "B29")["title"] == "문화관에서 학림관까지"


def test_route_search_attaches_floor_guide_without_kakao_key(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    result = guide_app.route_search("B28", "B24")
    assert result["status"] == "missing_key"
    assert result["floor_guide"]["title"] == "오르막 없이 동대입구에서 팔정도까지"
    assert "floor_guide" not in guide_app.route_search("B24", "B28")
