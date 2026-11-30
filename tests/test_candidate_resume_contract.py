import json
from pathlib import Path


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

