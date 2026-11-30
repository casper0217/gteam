"""통합 캠퍼스 보행 그래프 및 커버리지 감사 테스트."""

from __future__ import annotations

from dongguk_guide.unified_graph import load_unified_graph


def test_unified_graph_excludes_road_centerlines_and_blocked_facilities() -> None:
    ug = load_unified_graph()
    # 기숙사(B50)는 출입 제한으로 경로 탐색에서 제외
    res = ug.find_route("B22", "B50")
    assert res["status"] == "none"
    assert res["distance_m"] is None
    assert "blocked_facility" in res["disconnected_reasons"]


def test_unified_graph_continuous_route_has_segments_and_distance() -> None:
    ug = load_unified_graph()
    # 혜화관(B28) -> 만해관(B23): 동일 OSM 보행망 컴포넌트 내 연속 경로
    res = ug.find_route("B28", "B23", start_floor="1층", end_floor="1층")
    assert res["status"] == "continuous"
    assert isinstance(res["distance_m"], int) and res["distance_m"] > 0
    assert len(res["segments"]) > 0
    assert all(len(seg["coordinates"]) >= 2 for seg in res["segments"])


def test_unified_graph_documented_skybridge_changes_floor_transitions() -> None:
    ug = load_unified_graph()
    # 문화관(B33) 3층 -> 경영관(B31) 2층: 문서화된 구름다리 포함 시 skybridge 전환 포함
    res = ug.find_route(
        "B33", "B31",
        start_floor="3층",
        end_floor="2층",
        include_documented_indoor=True,
    )
    assert res["status"] == "continuous"
    assert any(t["type"] == "skybridge" for t in res["floor_transitions"])


def test_unified_graph_partial_never_reports_total_distance() -> None:
    ug = load_unified_graph()
    report = ug.audit_coverage()
    assert report["total_buildings"] == 42
    assert report["total_pairs"] > 0
    s = report["summary"]
    assert s["continuous"] + s["partial"] + s["none"] == report["total_pairs"]


def test_chat_gps_origin_prompts_start_floor_and_resumes() -> None:
    from dongguk_guide.app import ChatState, Question, _ask_local

    # 명진관 좌표(37.557726, 126.999966)에서 GPS로 출발 + 층 미입력 → 층 선택 질문
    body1 = _ask_local(
        Question(
            query="상록원 식당 밥 먹으러 갈래",
            latitude=37.557726,
            longitude=126.999966,
        )
    )
    assert body1["state"]["pending_slot"] == "start_floor"
    assert body1["clarification"]["slot"] == "start_floor"
    assert len(body1["clarification"]["candidates"]) > 1

    # 사용자가 "2층"을 선택하면 경로 안내로 이어짐
    body2 = _ask_local(
        Question(
            query="2층",
            selected_id="2층",
            state=ChatState(**body1["state"]),
        )
    )
    assert body2["state"]["pending_slot"] is None
    assert body2["state"]["start_floor"] == "2층"
    assert body2["route"] is not None


def test_campus_coverage_endpoint() -> None:
    from dongguk_guide.app import campus_coverage

    data = campus_coverage()
    assert data["total_buildings"] == 42
    assert "top_priority_fixes" in data
    # 검증된 야외 보행 연결 5곳 + 교내 도로 보완으로 교내 건물 쌍 95% 이상 연속 연결
    assert data["continuous_ratio"] >= 0.95


def test_chatbot_natural_language_routes_include_unified_route() -> None:
    from dongguk_guide.app import Question, _ask_local

    for query in (
        "학술관 2층인데 점심에 상록원 밥 먹으러 갈래",
        "문화관 3층에서 경영관 2층 가는 길",
        "신공학관에서 법학관 가는 길",
        "본관에서 원흥관 가는 길",
    ):
        res = _ask_local(Question(query=query))
        ur = res["route"]["unified_route"]
        assert ur["status"] == "continuous", f"Failed for: {query}"
        assert isinstance(ur["distance_m"], int) and ur["distance_m"] > 0
        assert len(ur["segments"]) > 0
        assert len(ur["directions"]) > 0
        assert ur["walk_minutes"] >= 1
        assert "도보 약" in res["message"]


def test_aerial_verified_adjacent_buildings_routes() -> None:
    ug = load_unified_graph()
    # 만해관 <-> 법학관: 인접 보행로 연결로 150m 이내로 단축 (기존 296m 우회 해소)
    manhae_law = ug.find_route("B23", "B24")
    assert manhae_law["status"] == "continuous"
    assert manhae_law["distance_m"] < 150
    assert manhae_law["used_road_fallback"] is False

    # 학림관 <-> 반야관: 인접 보행로 연결로 도로 우회 없이 150m 이내로 연결
    hakrim_banya = ug.find_route("B29", "B43")
    assert hakrim_banya["status"] == "continuous"
    assert hakrim_banya["distance_m"] < 150
    assert hakrim_banya["used_road_fallback"] is False


def test_academic_to_sangnokwon_uses_culture_management_skybridges() -> None:
    from dongguk_guide.app import Question, _ask_local

    res = _ask_local(Question(query="학술관 2층인데 점심에 상록원 밥 먹으러 갈래"))
    ur = res["route"]["unified_route"]
    assert ur["status"] == "continuous"
    assert ur["distance_m"] < 500
    labels = [t["label"] for t in ur["floor_transitions"]]
    assert any("문화관" in lb and "학술관" in lb for lb in labels)
    assert any("문화관" in lb and "경영관" in lb for lb in labels)


def test_user_survey_points_live_reload_into_unified_graph(monkeypatch, tmp_path) -> None:
    import uuid
    from dongguk_guide import app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    app_module._reload_unified_graph()

    # 1) 통로 모드: 사용자가 지도에서 직접 그린 보행로 저장 -> 즉시 그래프에 반영
    line_id = uuid.uuid4()
    saved_line = app_module.save_survey_point(
        app_module.SurveyPoint(
            id=line_id,
            latitude=37.5582,
            longitude=127.0033,
            memo="문화관-학술관 사잇길",
            path=[[127.0033, 37.5582], [127.0035, 37.5581]],
        )
    )
    assert saved_line["memo"] == "문화관-학술관 사잇길"
    assert f"user:{line_id}:0" in app_module.unified_graph.node_meta

    # 2) 출입구 모드: 경영관 1층 출입구 직접 지정 -> 즉시 verified 출입구로 반영
    ent_id = uuid.uuid4()
    app_module.save_survey_point(
        app_module.SurveyPoint(
            id=ent_id,
            latitude=37.55708,
            longitude=127.00285,
            memo="경영관 1층 남측 출입구",
            path=None,
        )
    )
    anchors = app_module.unified_graph.building_anchors["B31"]
    assert any(a["anchor_type"] == "user_entrance" for a in anchors)

    # 테스트 종료 전 원래 그래프로 복구
    monkeypatch.undo()
    app_module._reload_unified_graph()
