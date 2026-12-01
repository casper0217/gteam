import pytest

from dongguk_guide import classic_app as guide_app
from dongguk_guide.shortcuts import FLOOR_M, router

PALJEONGDO = {"name": "팔정도", "latitude": 37.5582576552459, "longitude": 127.000215037458}


def kinds(result):
    return [step["kind"] for step in result["steps"]]


def test_hyehwa_to_law_school_uses_elevator_and_bridge():
    result = router().route({"id": "B28"}, {"id": "B24"})
    assert kinds(result) == ["elevator", "bridge"]
    assert (result["steps"][0]["from_floor"], result["steps"][0]["to_floor"]) == ("1", "4")
    assert result["steps"][1]["to_floor"] == "1" and "구름다리" in result["steps"][1]["text"]


def test_munhwa_to_law_school_chains_video_shortcuts():
    texts = " ".join(step["text"] for step in router().route({"id": "B33"}, {"id": "B24"})["steps"])
    for phrase in ("사회과학관·경영관 엘리베이터", "3층", "혜화관 1층", "4층", "구름다리"):
        assert phrase in texts


def test_manhae_square_to_paljeongdo_takes_main_hall_elevator():
    result = router().route({"id": "B45"}, PALJEONGDO)
    assert kinds(result) == ["walk", "elevator", "walk"]
    assert "본관 엘리베이터" in result["steps"][1]["text"] and result["steps"][1]["to_floor"] == "3"


def test_dorm_to_library_rides_new_engineering_building_to_9th_floor():
    result = router().route({"id": "B50"}, {"id": "B46"})
    assert kinds(result) == ["indoor", "elevator", "walk"]
    assert result["steps"][1]["to_floor"] == "9"


def test_plain_outdoor_routes_are_left_to_kakao():
    assert router().route({"id": "B22"}, {"id": "B29"}) is None


def test_reverse_direction_reads_naturally():
    steps = router().route({"id": "B24"}, {"id": "B28"})["steps"]
    assert steps[0]["text"].startswith("법학관 1층에서 구름다리를 건너면")
    assert steps[1]["kind"] == "elevator" and steps[1]["to_floor"] == "1"


def test_building_heights_follow_video_facts():
    base = router().base_elevation
    # 혜화관 4층 = 법학관 1층, 사회과학관 3층 = 혜화관 1층, 본관 3층 = 팔정도
    assert base["B28"] + 3 * FLOOR_M == pytest.approx(base["B24"], abs=0.5)
    assert base["B32"] + 2 * FLOOR_M == pytest.approx(base["B28"], abs=0.5)
    assert base["B1"] + 2 * FLOOR_M == pytest.approx(base["P:paljeongdo"], abs=0.5)


def test_route_search_puts_shortcut_first_without_kakao_key(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    result = guide_app.route_search("B33", "B24")
    assert result["status"] == "missing_key"
    assert result["message"].startswith("지름길 경로: 문화관 → 법학관")
    assert result["shortcut"]["floor_changes"] >= 2
    assert {source["id"] for source in result["shortcut"]["sources"]} >= {"S1", "V1"}
    assert "shortcut" not in guide_app.route_search("B22", "B29")
