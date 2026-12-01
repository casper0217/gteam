import json
from pathlib import Path

from dongguk_guide.app import ChatState, Question, ask

FIXTURE = Path(__file__).parent / "fixtures" / "candidate_resume_cases.json"


def test_candidate_clarification_keeps_intent_and_pending_slot():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))

    assert len(cases) == 2
    for case in cases:
        state = case["state"]
        assert state["intent"] in {"facility_lookup", "route_search"}
        assert state["pending_slot"] == "place_candidate"
        assert case["selected_id"] in state["candidate_ids"]

    facility_case, route_case = cases
    assert facility_case["state"]["intent"] == "facility_lookup"
    assert facility_case["expected_resume"]["next_action"] == "answer_facility_location"
    assert route_case["state"]["intent"] == "route_search"
    assert route_case["expected_resume"]["next_action"] == "ask_start_building"
    assert route_case["expected_resume"]["pending_slot"] == "current_building_id"


def test_candidate_clarification_live_ask_matches_fixture_cases():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))

    for case in cases:
        first = ask(Question(query=case["query"]))
        assert first["state"]["intent"] == case["state"]["intent"]
        assert first["state"]["pending_slot"] == "place_candidate"
        assert first["state"]["candidate_ids"] == case["state"]["candidate_ids"]
        assert first["clarification"]["slot"] == "place_candidate"

        resumed = ask(
            Question(
                query=case["selected_id"],
                state=ChatState(**first["state"]),
                selected_id=case["selected_id"],
            )
        )
        expected = case["expected_resume"]
        assert resumed["state"]["intent"] == expected["intent"]
        if expected["next_action"] == "answer_facility_location":
            assert resumed["state"]["pending_slot"] is None
            assert resumed["facilities"][0]["floor"] == expected["floor"]
        elif expected["next_action"] == "ask_start_building":
            assert resumed["state"]["pending_slot"] == expected["pending_slot"]
            assert resumed["state"]["destination_building_id"] == expected["destination_building_id"]
