from dongguk_guide import app, route_advisor
from dongguk_guide.campus_courses import reference_courses


def test_reference_courses_combine_two_documented_bridges_and_preserve_unknown_transfers():
    course = reference_courses(app.indoor_access_data, "경영관", "학술관")[0]
    assert course["title"] == "경영관 → 문화관 → 학술관"
    assert [item["id"] for item in course["evidence"]] == ["culture-management", "culture-academic"]
    assert any(row["phase"] == "건물 내 이동" and "확인 필요" in row["text"] for row in course["steps"])
    assert reference_courses(app.indoor_access_data, "신공학관", "남산학사(기숙사)") == []


def test_natural_route_request_can_choose_a_combined_course(monkeypatch):
    monkeypatch.setattr(route_advisor, "configured", lambda: True)
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    def interpret(question, places, current):
        assert {row["id"] for row in places} == {"B31", "B34"}
        return {"start_id": "B31", "end_id": "B34", "start_floor": None, "end_floor": None, "mode": "SHORTEST"}

    def recommend(question, context, candidates):
        assert context["start"] == "경영관"
        assert "비 피해서" in question
        candidate = next(row for row in candidates if row["source"] == "교내 연결 동선 참고")
        return {
            "route_id": candidate["id"], "preference": "indoors", "reason": "두 연결 통로를 이용하는 후보입니다.",
            "evidence_ids": [row["id"] for row in candidate["evidence"]],
        }

    monkeypatch.setattr(route_advisor, "interpret_route", interpret)
    monkeypatch.setattr(route_advisor, "recommend_route", recommend)
    response = app.ask(app.Question(query="경영관에서 학술관까지 비 피해서 실내 위주로 갈래"))
    route = response["route"]
    assert route["status"] == "reference"
    assert len(route["paths"]) == 2
    assert route["paths"][0][-1] != route["paths"][1][0]
    assert route["ai_recommendation"]["chosen"]
    assert route["ai_recommendation"]["preference"] == "indoors"


def test_advisor_rejects_out_of_scope_evidence_and_unverified_step_free(monkeypatch):
    options = [{"id": "route-1", "step_free": None, "evidence": [{"id": "bridge"}]}]
    model_output = {"route_id": "route-1", "preference": "step_free", "reason": "승강기 이용", "evidence_ids": ["bridge"]}
    monkeypatch.setattr(route_advisor, "_structured_reply", lambda *args: model_output)
    assert route_advisor.recommend_route("계단 없이", {"mode": "ACCESSIBLE"}, options) is None

    model_output.update(preference="general", evidence_ids=["unknown"])
    assert route_advisor.recommend_route("가는 길", {"mode": "SHORTEST"}, options) is None


def test_model_failure_preserves_visible_routes(monkeypatch):
    monkeypatch.setattr(route_advisor, "configured", lambda: True)
    monkeypatch.setattr(route_advisor, "recommend_route", lambda *args: None)
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)
    response = app.ask(app.Question(query="학술관에서 상록원"))
    assert response["route"]["paths"]
    assert response["route"]["status"] == "reference"
    assert response["route"]["ai_recommendation"] == {"status": "unavailable"}

def test_route_followup_reuses_endpoints_and_supplies_new_preference(monkeypatch):
    monkeypatch.setattr(route_advisor, "configured", lambda: True)
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    def choose(question, context, candidates):
        assert question == "비 안 맞는 길로 다시 알려줘"
        assert context["start"] == "경영관"
        assert context["destination"] == "학술관"
        candidate = next(option for option in candidates if option["source"] == "교내 연결 동선 참고")
        return {
            "route_id": candidate["id"], "preference": "indoors", "reason": "구름다리 연결 참고",
            "evidence_ids": [candidate["evidence"][0]["id"]],
        }

    monkeypatch.setattr(route_advisor, "recommend_route", choose)
    response = app.ask(app.Question(
        query="비 안 맞는 길로 다시 알려줘",
        state=app.ChatState(intent="route_search", current_building_id="B31", destination_building_id="B34"),
    ))
    assert response["route"]["ai_recommendation"]["preference"] == "indoors"
