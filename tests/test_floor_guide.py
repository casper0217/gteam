from dongguk_guide import classic_app as guide_app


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


def test_floor_guide_video_is_continuous_clip_with_track():
    for passage in guide_app.passages["passages"]:
        assert (guide_app.DATA / passage["video"]).is_file(), passage["video"]
        clip = passage["clip"]
        times = [point["source_seconds"] for point in passage["waypoints"]]
        assert times == sorted(times)
        assert clip["source_start"] <= times[0] and times[-1] <= clip["source_end"]
    guide = guide_app.floor_guide("B28", "B24")
    video = guide["video"]
    assert video["url"].endswith("/dongdae-ipgu-to-paljeongdo.mp4")
    # 혜화관 진입(원본 99초) 2초 전부터 법학관 진입(원본 110초) 2.5초 뒤까지, 클립 시작은 원본 86.5초
    assert (video["start"], video["end"]) == (10.5, 26.0)
    assert [step["at"] for step in guide["steps"]] == [12.5, 15.5, 21.0, 23.5]
    assert all(video["start"] <= step["at"] <= video["end"] for step in guide["steps"])
    track_times = [t for t, _, _ in video["track"]]
    assert track_times == sorted(track_times) and len(track_times) >= 2
    for _, lat, lng in video["track"]:
        assert 37.55 < lat < 37.57 and 126.99 < lng < 127.01


def test_route_request_without_destination_opens_route_form():
    for query in ("길찾기", "길 찾아줘"):
        answer = guide_app.ask(guide_app.Question(query=query))
        assert answer["route_form"] == {"start_id": ""}
    assert guide_app.ask(guide_app.Question(query="명진관에서 길찾기"))["route_form"] == {"start_id": "B22"}
    resolved = guide_app.ask(guide_app.Question(query="명진관에서 중앙도서관 가는길"))
    assert "route_form" not in resolved and resolved["start_id"] == "B22"
