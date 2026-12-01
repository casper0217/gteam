import pytest
from fastapi import HTTPException

from dongguk_guide.app import (
    ChatState,
    Question,
    RouteRequest,
    ask,
    buildings,
    destination_service,
    route_search_post,
    search,
)


def test_destination_only_routes_then_offers_services(monkeypatch):
    from dongguk_guide import app as guide

    monkeypatch.setattr(guide.route_advisor, "configured", lambda: False)
    monkeypatch.setattr(guide, "_route_with_campus_guide", lambda *args, **kwargs: {
        "status": "ok", "message": "상록원으로 안내합니다.",
    })
    first = ask(Question(query="상록원"))
    assert first["state"]["destination_building_id"] == "B42"
    assert first["clarification"]["slot"] == "current_building_id"
    reply = ask(Question(query="명진관", state=ChatState(**first["state"])))
    assert reply["route"]["status"] == "ok"
    assert reply["destination_services"]["building_id"] == "B42"
    assert reply["destination_services"]["title"] == "상록원 편의시설"
    assert "어떤 편의시설" in reply["destination_services"]["question"]
    services = {item["id"]: item for item in reply["destination_services"]["options"]}
    assert services["F89"]["has_menu"]
    assert services["F17"]["location"] == "상록원 1층"
    assert services["F17"]["description"]


def test_followup_service_search_stays_at_the_destination(monkeypatch):
    from dongguk_guide import app as guide

    monkeypatch.setattr(guide.route_advisor, "configured", lambda: False)
    state = ChatState(intent="route_search", current_building_id="main", destination_building_id="B33")
    reply = ask(Question(query="프린트 가격 알려줘", state=state))
    options = reply["destination_services"]["options"]
    assert {item["location"] for item in options} == {"문화관 1층"}
    assert "인쇄 가격은 확인된 자료가 없습니다" in reply["message"]
    assert "question" not in reply["destination_services"]

    state.destination_building_id = "B42"
    absent = ask(Question(query="프린트", state=state))
    assert "상록원에서 등록된 프린터기 정보를 찾지 못했어요" in absent["message"]
    meal = ask(Question(query="학식", state=state))
    assert any(item["id"] == "F89" and item["has_menu"] for item in meal["destination_services"]["options"])


def test_destination_dining_uses_the_selected_restaurants_source(monkeypatch):
    from dongguk_guide import app as guide

    monkeypatch.setattr(guide, "card_menu", lambda card_id: (
        {"kind": "image", "image_url": "/menus/F242/image"} if card_id == "F242"
        else {"kind": "text", "today_meals": []}
    ))
    assert destination_service("B42", "F89")["menu"]["source_url"] == guide.menus.COOP_WEEK_URL
    dflex = destination_service("B31", "F242")["menu"]
    assert dflex["source_url"] == guide.menus.DFLEX_LIST_URL
    assert dflex["image_url"] == "/classic/menus/F242/image"
    assert destination_service("B42", "F17")["menu"] is None
    with pytest.raises(HTTPException) as error:
        destination_service("B42", "F242")
    assert error.value.status_code == 404


def test_floor_normalization_matches_basement_aliases():
    for query_floor in ("B1", "B1층", "지하 1층", "지하1층", "b1"):
        result = search(q="남자화장실", building_id="myeongjin", floor=query_floor)
        assert [f["id"] for f in result["facilities"]] == ["mj-men-b1"]


def test_demo_scenarios_facility_lookup():
    # ① 본관에서 우산 대여
    umbrella = ask(Question(query="본관에서 우산 어디서 빌려?"))
    assert umbrella["intent"] == "facility_lookup"
    assert [(f["name"], f["floor"]) for f in umbrella["facilities"]] == [("학생서비스센터", "3층")]

    # ② 명진관 여자화장실 (복수 층)
    restroom = ask(Question(query="명진관 1층인데 여자화장실은?"))
    assert {f["floor"] for f in restroom["facilities"]} == {"2층", "3층"}

    # 명진관 출력 (별칭 -> 프린터기 1층)
    printer = ask(Question(query="명진관에서 출력 어디서 해?"))
    assert [(f["name"], f["floor"]) for f in printer["facilities"]] == [("프린터기", "1층")]


def test_demo_scenario_multiturn_route_and_correction(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)

    # ④-1: 목적지만 먼저 말한 경우 -> 출발지 질문
    step1 = ask(Question(query="본관 어떻게 가?"))
    assert step1["state"]["intent"] == "route_search"
    assert step1["state"]["destination_building_id"] == "main"
    assert step1["state"]["pending_slot"] == "current_building_id"
    assert "어느 건물" in step1["message"]

    # ④-2: 출발지 "명진관" 응답 -> 목적지 유지 + 출발지 채워짐
    step2 = ask(Question(query="명진관", state=ChatState(**step1["state"])))
    assert step2["state"]["current_building_id"] == "myeongjin"
    assert step2["state"]["destination_building_id"] == "main"
    assert step2["state"]["pending_slot"] is None
    assert step2["route"]["status"] == "reference"
    assert step2["route"]["paths"]
    assert step2["route"]["distance_m"] is None

    # 정정: "아니, 본관에서 출발해" -> 같은 건물(same_building)
    step3 = ask(Question(query="아니, 본관에서 출발해", state=ChatState(**step2["state"])))
    assert step3["state"]["current_building_id"] == "main"
    assert step3["route"]["status"] == "same_building"

    # 다시 시작 -> 상태 초기화
    step4 = ask(Question(query="다시 시작", state=ChatState(**step3["state"])))
    assert step4["state"] == ChatState().model_dump()


def test_route_search_post_contract_and_errors(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)

    # 동일 건물 + 시설 ID 포함
    same = route_search_post(
        RouteRequest(
            start_building_id="myeongjin",
            end_building_id="myeongjin",
            facility_id="mj-printer",
        )
    )
    assert same["status"] == "same_building"
    assert same["building_ids"] == ["myeongjin"]
    assert same["distance_m"] is None
    assert same["destination"]["facility_id"] == "mj-printer"

    # 명진관과 본관 사이의 연속 보행선이 미확인
    unavail = route_search_post(
        RouteRequest(start_building_id="myeongjin", end_building_id="main")
    )
    assert unavail["status"] == "reference"
    assert unavail["paths"]
    assert unavail["distance_m"] is None

    # 존재하지 않는 건물 ID -> 404
    with pytest.raises(HTTPException) as exc_404:
        route_search_post(
            RouteRequest(start_building_id="unknown-bldg", end_building_id="main")
        )
    assert exc_404.value.status_code == 404

    # 시설 ID가 도착 건물에 속하지 않음 -> 422
    with pytest.raises(HTTPException) as exc_422:
        route_search_post(
            RouteRequest(
                start_building_id="myeongjin",
                end_building_id="main",
                facility_id="mj-printer",
            )
        )
    assert exc_422.value.status_code == 422

    # 잘못된 경로 모드 -> 422
    with pytest.raises(HTTPException) as exc_mode:
        route_search_post(
            RouteRequest(
                start_building_id="myeongjin",
                end_building_id="main",
                mode="INVALID_MODE",
            )
        )
    assert exc_mode.value.status_code == 422


def test_buildings_endpoint_omits_facilities():
    items = buildings()
    assert {b["id"] for b in items} == {"myeongjin", "main"}
    assert all("facilities" not in b for b in items)

@pytest.mark.parametrize("query, floor", [
    ("경영관 1층에서 신공학관", "1층"),
    ("경영관에서 신공학관", None),
])
def test_two_buildings_without_route_keyword(query, floor, monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)
    result = ask(Question(query=query))
    assert result["intent"] == "route_search"
    assert result["state"]["current_building_id"] == "B31"
    assert result["state"]["destination_building_id"] == "B51"
    assert result["route"]["campus_guide"]["start_floor"] == floor


def test_print_request_prioritizes_current_floor_and_routes_to_selected_facility(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    business = ask(Question(query="경영관 1층인데 프린트하고 싶어"))
    facility = business["facilities"][0]
    assert (facility["name"], facility["floor"]) == ("프린터기", "3층")
    assert business["state"]["start_floor"] == "1층"
    route = ask(Question(
        query="프린터기 길찾기", state=ChatState(**business["state"]), route_to_id=facility["id"],
    ))["route"]
    assert route["status"] == "same_building"
    assert route["destination"]["floor"] == "3층"
    assert route["paths"] == []

    prompt = ask(Question(query="가까운 프린트"))
    engineering = ask(Question(query="신공학관 9층", state=ChatState(**prompt["state"])))
    assert [f["floor"] for f in engineering["facilities"]] == ["9층", "3층"]

    current = ask(Question(query="신공학관 9층에 있어"))
    followup = ask(Question(query="인쇄 어디서 해?", state=ChatState(**current["state"])))
    assert [f["floor"] for f in followup["facilities"]] == ["9층", "3층"]


def test_verified_campus_path_takes_priority_over_public_walk(monkeypatch):
    from dongguk_guide import app as app_module

    campus = {"status": "ok", "distance_m": 100, "source": "campus"}
    public = {"status": "ok", "distance_m": 80, "source": "공개 보행망"}
    monkeypatch.setattr(app_module, "_campus_route", lambda *args, **kwargs: campus)
    monkeypatch.setattr(app_module, "_osm_campus_route", lambda *args, **kwargs: public)
    route = app_module._compute_route("B31", "B51")
    assert route["source"] == "campus"
    assert route["alternatives"] == [public]
