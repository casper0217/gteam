import copy
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

import dongguk_guide.app as app_module
from dongguk_guide.app import (
    EntranceSurveyUpdate,
    Question,
    ask,
    campus_access_survey,
    campus_corridor_survey,
    campus_intelligence,
    indoor_access,
    map_config,
    record_entrance_survey,
    route_preview,
)

DATA = Path(__file__).resolve().parents[1] / "data"


def read(name: str):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def test_access_and_corridor_survey_referential_integrity():
    snapshot = read("campus_map_snapshot.json")
    access = read("campus_access_survey.json")
    corridors = read("campus_corridor_survey.json")
    indoor = read("indoor_access.json")

    snapshot_ids = {b["id"] for b in snapshot["buildings"]}
    access_ids = {r["building_id"] for r in access["records"]}
    assert len(access_ids) == len(access["records"])
    assert access_ids.issubset(snapshot_ids)

    for corridor in corridors["corridors"]:
        assert set(corridor["building_ids"]).issubset(access_ids)
        assert set(corridor["roadview_ids"]).issubset(access_ids)

    for item in [*indoor["connections"], *indoor["elevators"]]:
        assert item["source_building_id"] in snapshot_ids


def test_survey_and_indoor_endpoints():
    all_access = campus_access_survey()
    assert len(all_access["records"]) >= 40

    hyehwa_annex = campus_access_survey("B53")
    assert hyehwa_annex["name"] == "혜화별관"
    assert hyehwa_annex["observation_type"] == "entrance"

    myeongjin_by_catalog = campus_access_survey("myeongjin")
    assert myeongjin_by_catalog["building_id"] == "B22"

    with pytest.raises(HTTPException) as exc:
        campus_access_survey("NON_EXISTENT")
    assert exc.value.status_code == 404

    mj_corridors = campus_corridor_survey("myeongjin")["corridors"]
    assert any(c["id"] == "paljeongdo-inner" for c in mj_corridors)

    indoor = indoor_access()
    assert len(indoor["connections"]) >= 3
    assert len(indoor["elevators"]) >= 1


def test_chat_entrance_and_indoor_answers(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    # 출입구 질문
    ent = ask(Question(query="혜화별관 출입구"))
    assert "혜화별관" in ent["message"]
    assert "유리 출입문" in ent["message"]

    # 구름다리 질문
    bridge = ask(Question(query="문화관 구름다리"))
    assert "경영관" in bridge["message"]
    assert "학술관" in bridge["message"]

    # 별칭(본관)으로 미등록 엘리베이터 질문 시 타 건물(신공학관)이 섞이지 않아야 함
    main_elev = ask(Question(query="본관 엘리베이터"))
    assert "신공학관" not in main_elev["message"]
    assert "아직 등록되지 않았습니다" in main_elev["message"]

    # 계단 없이 길찾기 -> route_search 의도 + ACCESSIBLE 모드 유지
    accessible_route = ask(Question(query="명진관에서 계단없이 본관 어떻게 가?"))
    assert accessible_route["intent"] == "route_search"
    assert accessible_route["mode"] == "ACCESSIBLE"
    assert accessible_route["state"]["current_building_id"] == "myeongjin"
    assert accessible_route["state"]["destination_building_id"] == "main"


def test_route_preview_supports_snapshot_and_catalog_ids():
    straight = route_preview("B22", "B1", shape="straight")
    assert straight["status"] == "reference_line"
    assert len(straight["paths"][0]) == 2

    curve = route_preview("myeongjin", "main", shape="curve")
    assert curve["status"] == "reference_line"
    assert len(curve["paths"][0]) == 25

    same = route_preview("myeongjin", "B22")
    assert same["status"] == "same_building"

    with pytest.raises(HTTPException) as exc_422:
        route_preview("B22", "B1", shape="zigzag")
    assert exc_422.value.status_code == 422

    with pytest.raises(HTTPException) as exc_404:
        route_preview("UNKNOWN", "B1")
    assert exc_404.value.status_code == 404


def test_map_config_exposes_provider_flags_only():
    cfg = map_config()
    assert "providers" in cfg
    assert "google" not in cfg["providers"]
    for key in ("kakao_js", "kakao_rest", "tmap", "naver", "openai"):
        assert isinstance(cfg["providers"][key], bool)


def test_campus_intelligence_and_student_alias_queries():
    intel = campus_intelligence()
    assert intel["providers_policy"]["excluded"] == ["google"]
    assert intel["stats"]["total_buildings"] == 42
    assert intel["stats"]["buildings_with_floor_info"] == 19

    mgt = campus_intelligence("B31")
    assert mgt["name"] == "경영관"
    assert "경관" in mgt["aliases"]
    assert any(f["floor"] == "B1층" and "D-Flex" in f["items"] for f in mgt["floors"])

    # 학생 별칭 기반 19개 건물 층별 검색
    soc = ask(Question(query="사과관 복사실 어디야?"))
    assert any(f["building_name"] == "사회과학관" and f["floor"] == "2층" for f in soc["facilities"])

    eng = ask(Question(query="신공 여자샤워실 몇 층?"))
    assert any(f["building_name"] == "신공학관" and f["floor"] == "7층" for f in eng["facilities"])

    lib = ask(Question(query="중도 무인발급기"))
    assert any(f["building_name"] == "중앙도서관" and f["floor"] == "2층" for f in lib["facilities"])

    esc = ask(Question(query="동대입구역 에스컬레이터"))
    assert "에스컬레이터" in esc["message"]


def test_record_entrance_survey_persists_to_data_dir(tmp_path, monkeypatch):
    # 원본 data/ 파일을 건드리지 않고 임시 디렉터리에서 저장·동기화 검증
    access_copy = copy.deepcopy(app_module.access_survey)
    intel_copy = copy.deepcopy(app_module.campus_intel)
    access_by_b = {r["building_id"]: r for r in access_copy["records"]}
    intel_by_b = {}
    for b in intel_copy["buildings"]:
        intel_by_b[b["id"]] = b
        if b.get("catalog_id"):
            intel_by_b[b["catalog_id"]] = b

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    monkeypatch.setattr(app_module, "access_survey", access_copy)
    monkeypatch.setattr(app_module, "access_by_building", access_by_b)
    monkeypatch.setattr(app_module, "campus_intel", intel_copy)
    monkeypatch.setattr(app_module, "intel_by_id", intel_by_b)

    res = record_entrance_survey(
        EntranceSurveyUpdate(
            building_id="B1",
            entrance_latitude=37.55841,
            entrance_longitude=126.99951,
            entrance_label="본관 남쪽 정문 유리문",
            step_free=False,
            access_notes="정문 앞 계단 확인",
        )
    )
    assert res["status"] == "saved"
    assert res["record"]["entrance_point"] == {"latitude": 37.55841, "longitude": 126.99951}
    assert res["record"]["step_free"] is False
    assert res["record"]["usable_as_route_node"] is True
    assert (tmp_path / "campus_access_survey.json").exists()
    assert (tmp_path / "campus_intelligence.json").exists()
    saved_intel = json.loads((tmp_path / "campus_intelligence.json").read_text(encoding="utf-8"))
    b1 = next(b for b in saved_intel["buildings"] if b["id"] == "B1")
    assert b1["roadview_survey"]["entrance_label"] == "본관 남쪽 정문 유리문"


def test_automated_campus_route_narration_and_indoor_shortcut(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    # 사회과학관 2층 -> 만해광장
    res = ask(Question(query="사회과학관 2층에 있는데 만해광장 가고싶어"))
    assert res["intent"] == "route_search"
    assert res["state"]["current_building_id"] == "B32"
    assert res["state"]["destination_building_id"] == "B45"
    assert res["campus_map_cards"] == []
    guide = res["route"]["campus_guide"]
    assert guide["start_floor"] == "2층"
    assert guide["start_name"] == "사회과학관"
    assert guide["end_name"] == "만해광장"
    assert any("2층" in s["text"] for s in guide["steps"])
    assert [guide["roadview_points"][i]["role"] for i in (0, -1)] == ["출발", "도착"]

    # 문화관 3층 -> 경영관 2층 (실내 구름다리 자동 인식)
    bridge = ask(Question(query="문화관 3층에서 경영관 2층 가는 길"))
    b_guide = bridge["route"]["campus_guide"]
    assert bridge["route"]["status"] == "reference"
    assert bridge["route"]["paths"] == [[[127.0029115, 37.5573949], [127.0028888, 37.5573071]]]
    assert b_guide["indoor_shortcut"] is not None
    assert b_guide["indoor_shortcut"]["kind"] == "구름다리"
    assert any(s["phase"] == "건물 연결 통로" for s in b_guide["steps"])


def test_unmapped_indoor_connection_preserves_outdoor_path_and_floor_context(monkeypatch):
    from dongguk_guide import app as app_module

    outdoor_path = [[127.0031, 37.5578], [127.0029, 37.5571]]

    def outdoor(*args, **kwargs):
        return {
            "status": "ok", "paths": [outdoor_path], "source": "교내 보행로",
            "distance_m": 237, "message": "야외 237m", "guidance": ["야외 보행 안내"],
        }

    monkeypatch.setattr(app_module, "_osm_campus_route", outdoor)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    initial = ask(Question(query="경영관 2층 가는 길"))
    answer = ask(Question(query="문화관 3층", state=app_module.ChatState(**initial["state"])))
    route = answer["route"]
    guide = route["campus_guide"]
    bridge = guide["indoor_option"]
    assert guide["start_floor"] == "3층"
    assert guide["end_floor"] == "2층"
    assert bridge["preferred"] is False
    assert guide["using_indoor"] is False
    assert (bridge["from_floor"], bridge["to_floor"]) == ("3층", "2층")
    assert bridge["path"] is None
    assert route["paths"] == [outdoor_path]
    assert route["distance_m"] == 237
    assert any(step["text"] == "1. 야외 보행 안내" for step in guide["steps"])

    reverse = app_module.route_search_post(app_module.RouteRequest(
        start_building_id="B31", end_building_id="B33", start_floor="2층", end_floor="3층",
    ))["campus_guide"]["indoor_option"]
    assert reverse["preferred"] is False
    assert (reverse["from_floor"], reverse["to_floor"]) == ("2층", "3층")
    assert reverse["path"] is None

    accessible = ask(Question(query="문화관 3층에서 경영관 2층까지 계단 없이 가는 길"))
    assert accessible["route"]["campus_guide"]["indoor_option"]["preferred"] is False
    unknown_floor = ask(Question(query="혜화관 4층에서 만해관 가는 길"))
    option = unknown_floor["route"]["campus_guide"]["indoor_option"]
    assert option["to_floor"] is None
    assert option["preferred"] is False


def test_missing_local_walk_does_not_create_a_straight_path(monkeypatch):
    from dongguk_guide import app as app_module

    monkeypatch.setattr(app_module, "osm_network", None)
    route = ask(Question(query="명진관에서 경영관 가는 길"))["route"]
    assert route["status"] == "route_unavailable"
    assert not route["paths"]
    assert route["distance_m"] is None
    guide = route["campus_guide"]
    assert guide["indoor_option"] is None
    assert len(guide["roadview_points"]) == 2


def test_verified_bridge_can_replace_walking_route_without_overlay(monkeypatch):
    from dongguk_guide import app as app_module

    bridge_path = [[127.0031, 37.5578], [127.0032, 37.5575], [127.0029, 37.5571]]
    first, *remaining = app_module.indoor_access_data["connections"]
    bridge = {
        **first, "verification": "verified", "currently_open": True, "distance_m": 85,
        "geometry": {"type": "LineString", "coordinates": bridge_path},
    }
    monkeypatch.setattr(app_module, "indoor_access_data", {"connections": [bridge, *remaining]})
    monkeypatch.setattr(app_module, "_osm_campus_route", lambda *args, **kwargs: {
        "status": "ok", "message": "야외 237m", "paths": [bridge_path[:2]], "distance_m": 237,
    })
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)

    answer = ask(Question(query="경영관 2층에서 문화관 3층 가는 길"))
    route = answer["route"]
    assert route["paths"] == [bridge_path[::-1]]
    assert route["distance_m"] == 85
    assert route["campus_guide"]["using_indoor"] is True


def test_campus_route_requires_stored_geometry_and_continuous_crossings(monkeypatch):
    from dongguk_guide import app as app_module

    start = [126.9998, 37.5580]
    junction = [126.9999, 37.5581]
    crossing = [127.0000, 37.5582]
    end = [127.0001, 37.5583]
    path = [junction, crossing, end]
    graph = {
        "vertices": ["A", "B", "C"],
        "edges": [
            {"id": "path", "from": "A", "to": "B", "distance_m": 15, "verification": "verified",
             "geometry": {"type": "LineString", "coordinates": [start, junction]}},
            {"id": "road", "from": "B", "to": "C", "distance_m": 30, "verification": "verified",
             "road_points": path},
        ],
        "verified_transitions": [
            {"incoming_edge_id": "path", "incoming_direction": "forward", "via_building_id": "B",
             "outgoing_edge_id": "road", "outgoing_direction": "forward"},
        ],
    }
    monkeypatch.setattr(app_module, "campus_graph", graph)

    assert app_module._campus_route("A", "C", None) is None
    graph["edges"][1]["geometry"] = {"type": "LineString", "coordinates": path}
    route = app_module._campus_route("A", "C", None)
    assert route["paths"] == [[start, junction, crossing, end]]
    assert route["distance_m"] == 45

    graph["edges"][1]["geometry"]["coordinates"] = [crossing, end]
    assert app_module._campus_route("A", "C", None) is None


def test_public_access_data_references_known_sources_and_buildings():
    data = indoor_access()
    campus = read("campus_map_snapshot.json")
    ids = {row["id"] for row in campus["buildings"]}
    names = {row["name"] for row in campus["buildings"]}
    connection_ids = {row["id"] for row in data["connections"]}
    assert len(connection_ids) == len(data["connections"])
    assert len(data["connections"]) >= 7
    for row in data["connections"]:
        assert {row["from"], row["to"]}.issubset(names)
    for row in data["documented_walks"]:
        assert set(row.get("connection_ids", ())).issubset(connection_ids)
        assert {row["from"]["building_id"], row["to"]["building_id"]} - {None} <= ids
    for row in data["survey_areas"]:
        assert set(row["building_ids"]).issubset(ids)
        assert row["geometry"] is None
        assert row["usable_for_routing"] is False
    for kind in ("connections", "elevators", "documented_walks", "survey_areas"):
        for row in data[kind]:
            assert row["source_refs"]
            assert set(row["source_refs"]).issubset(data["sources"])


def test_school_walks_and_restricted_connections_are_text_references(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)
    campus = ask(Question(query="혜화관에서 법학관 가는 길"))["route"]
    guidance = campus["campus_guide"]["documented_walks"][0]
    assert "정각교 → 만해관 → 법학관" in guidance["title"]
    assert guidance["sources"]
    assert campus["status"] == "reference"
    assert campus["paths"]

    dorm = ask(Question(query="신공학관에서 남산학사 가는 길"))["route"]
    option = dorm["campus_guide"]["indoor_option"]
    assert option["restricted"]
    assert not option["preferred"]
    assert any("출입증" in text for text in option["directions"])

    banya = ask(Question(query="반야관과 학림관 연결되나요?"))
    assert "반야관 4층" in banya["message"]
    assert "학림관 (연결층 미확인)" in banya["message"]

    station = ask(Question(query="동대입구역 6번 출구에서 신공학관 가는 길"))
    assert "교내 도로" in station["message"]
    assert station["route"] is None
    wrong_exit = ask(Question(query="동대입구역 1번 출구에서 신공학관 가는 길"))
    assert "6번 출구" not in wrong_exit["message"]


def test_academic_sangnok_report_uses_building_anchor_and_student_dining_floor():
    response = ask(Question(query="학술관 3층에서 상록원 식당에 밥 먹으러 가고 싶어"))
    route = response["route"]
    assert route["status"] == "reference"
    assert route["source"] == "남쪽 교내 동선"
    assert route["reported_route"]["field_verified"] is False
    assert route["reported_route"]["step_free"] is None
    assert route["distance_m"] is None
    assert route["destination"]["facility_id"] == "F89"
    assert route["destination"]["floor"] == "2층"
    start = route["campus_guide"]["building_locations"]["start"]
    assert start["name"] == "학술관"
    bridge_a, bridge_b, roadside, public_walk = route["paths"]
    assert route["status"] == "reference"
    assert bridge_a[0] == [127.0034632, 37.5580526]
    assert bridge_a[-1] != bridge_b[0]
    assert roadside[-1] != public_walk[0]
    assert route["reported_route"]["arrival_reference"] != public_walk[-1]
    assert route["campus_guide"]["roadview_points"][-1]["name"] == "상록원 임시 도착점"
    assert route["campus_guide"]["start_floor"] == "3층"
    assert route["reported_route"]["indoor_reference"]["connection_ids"] == ["culture-academic", "culture-management"]
    assert any(step["phase"] == "출발 쪽 연결" and "확인" in step["text"] for step in route["campus_guide"]["steps"])



def test_academic_sangnok_report_does_not_override_explicit_floor_or_accessibility(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)
    staff = ask(Question(query="학술관에서 상록원 교직원식당 가는 길"))["route"]
    assert staff["destination"]["floor"] == "3층"
    accessible = ask(Question(query="학술관에서 상록원까지 계단 없이 가는 길"))["route"]
    assert "reported_route" not in accessible
    reverse = ask(Question(query="상록원에서 학술관 가는 길"))["route"]
    assert "reported_route" not in reverse



def test_verified_route_combines_bridge_floor_change_and_walk_at_shared_junctions(monkeypatch):
    from dongguk_guide import app as app_module

    a, bridge, exit_point, b = [[127 + i * 0.0001, 37.558] for i in range(4)]
    edges = []
    for id_, start, end, floors, junctions, points, distance in (
        ("bridge", "B34", "B33", ("3층", "4층"), ("academic", "bridge"), [a, bridge], 30),
        ("stairs", "B33", "B33", ("4층", "3층"), ("bridge", "exit"), [bridge, exit_point], 20),
        ("walk", "B33", "B42", ("3층", "2층"), ("exit", "sangnok"), [exit_point, b], 60),
    ):
        edges.append({
            "id": id_, "label": id_, "from": start, "to": end, "verification": "verified",
            "from_floor": floors[0], "to_floor": floors[1],
            "from_junction": junctions[0], "to_junction": junctions[1], "distance_m": distance,
            "geometry": {"type": "LineString", "coordinates": points},
        })
    monkeypatch.setattr(app_module, "campus_graph", {
        "vertices": ["B34", "B33", "B42"], "edges": edges, "verified_transitions": [],
    })
    route = app_module.route_search("B34", "B42", start_floor="3층", end_floor="2층")
    assert route["edge_ids"] == ["bridge", "stairs", "walk"]
    assert route["paths"] == [[a, bridge, exit_point, b]]
    assert route["distance_m"] == 110
    assert "문화관 4층 → 문화관 3층" in route["guidance"][1]

    assert app_module._campus_route("B34", "B42", None, start_floor="1층") is None
    assert app_module._campus_route("B34", "B42", None, step_free=True) is None
    edges[1]["to_floor"] = "4층"
    assert app_module._campus_route("B34", "B42", None, start_floor="3층") is None


def test_survey_points_persist_memos_and_retries_update_the_same_point(tmp_path, monkeypatch):
    from dongguk_guide import app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    assert app_module.list_survey_points() == []
    point = app_module.SurveyPoint(
        id="ef18dff0-761c-4e64-9726-55392aa2c6ad",
        latitude=37.5580864,
        longitude=127.0035651,
        memo="학술관 쪽 구름다리 문",
    )
    saved = app_module.save_survey_point(point)
    assert app_module.list_survey_points() == [saved]

    edited = app_module.save_survey_point(point.model_copy(update={"memo": "학술관 3층 구름다리 문"}))
    assert app_module.list_survey_points() == [edited]
    assert edited["latitude"] == 37.5580864
    assert edited["memo"] == "학술관 3층 구름다리 문"


def test_survey_line_preserves_order_and_coexists_with_saved_points(tmp_path, monkeypatch):
    from dongguk_guide import app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    point = app_module.SurveyPoint(
        id="ef18dff0-761c-4e64-9726-55392aa2c6ad",
        latitude=37.558,
        longitude=127.003,
        memo="학술관 출입구",
    )
    saved_point = app_module.save_survey_point(point)
    line = app_module.SurveyPoint(
        id="ef18dff0-761c-4e64-9726-55392aa2c6ae",
        latitude=37.558,
        longitude=127.003,
        memo="학술관에서 문화관으로 이어지는 통로",
        path=[(127.003, 37.558), (127.0029, 37.5579), (127.0028, 37.5579)],
    )
    saved_line = app_module.save_survey_point(line)
    assert saved_line["path"] == [list(point) for point in line.path]
    assert app_module.list_survey_points() == [saved_point, saved_line]
    edited = app_module.save_survey_point(line.model_copy(update={"memo": "구름다리"}))
    assert edited["path"] == saved_line["path"]
    assert app_module.list_survey_points() == [saved_point, edited]
