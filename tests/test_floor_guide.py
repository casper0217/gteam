from dongguk_guide import app as guide_app


def texts(guide):
    return [step["text"] for step in guide["steps"]]


def test_passage_building_ids_and_photos_exist():
    building_ids = {b["id"] for b in guide_app.snapshot["buildings"]}
    for passage in guide_app.passages["passages"]:
        assert len(passage["waypoints"]) >= 2
        for point in passage["waypoints"]:
            assert point["place"] and point["text"]
            assert point["building_id"] is None or point["building_id"] in building_ids
            assert (guide_app.DATA / point["photo"]).is_file(), point["photo"]


def test_floor_guide_covers_floor_changes_between_buildings():
    steps = texts(guide_app.floor_guide("B28", "B24"))
    assert steps[0] == "혜화관 1층 로비에서 출발합니다."
    assert any("4층" in step for step in steps)
    assert any("구름다리" in step for step in steps)
    assert "법학관으로 들어갑니다" in steps[-1]

    assert any("9층" in step for step in texts(guide_app.floor_guide("B51", "B46")))


def test_floor_guide_photo_urls_point_to_mounted_files():
    mount = next(route for route in guide_app.app.routes if getattr(route, "name", "") == "campus_videos")
    for step in guide_app.floor_guide("B28", "B24")["steps"]:
        assert step["photo_url"].startswith(mount.path + "/")
        assert (guide_app.DATA / step["photo_url"].lstrip("/")).is_file()


def test_floor_guide_only_follows_recorded_direction():
    assert guide_app.floor_guide("B24", "B28") is None
    assert guide_app.floor_guide("B33", "B29")["title"] == "문화관에서 학림관까지"


def test_route_search_attaches_floor_guide_without_kakao_key(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    result = guide_app.route_search("B28", "B24")
    assert result["status"] == "missing_key"
    assert result["floor_guide"]["title"] == "오르막 없이 동대입구에서 팔정도까지"
    assert "floor_guide" not in guide_app.route_search("B24", "B28")


def test_route_search_returns_endpoint_coordinates_for_roadview(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    endpoints = guide_app.route_search("B28", "B24")["endpoints"]
    assert [point["name"] for point in endpoints] == ["혜화관", "법학관"]
    for point in endpoints:
        assert 37.5 < float(point["latitude"]) < 37.6
        assert 126.9 < float(point["longitude"]) < 127.1


def test_floor_guide_video_segment_matches_steps():
    seconds = guide_app.passages["video_step_seconds"]
    for passage in guide_app.passages["passages"]:
        assert (guide_app.DATA / passage["video"]).is_file(), passage["video"]
    guide = guide_app.floor_guide("B28", "B24")
    video = guide["video"]
    assert video["url"].endswith("/dongdae-ipgu-to-paljeongdo.mp4")
    # 혜화관 1층 로비(4번째 지점)부터 법학관 진입(7번째 지점)까지
    assert (video["start"], video["end"]) == (round(3 * seconds, 2), round(7 * seconds, 2))
    assert round((video["end"] - video["start"]) / seconds) == len(guide["steps"])
