from dongguk_guide import app
from dongguk_guide.osm_walk import CampusWalkNetwork


def test_jeonggak_bridge_follows_connected_osm_nodes(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)
    forward = app.ask(app.Question(query="혜화관 4층에서 만해관 정각교로 가는 길"))["route"]
    reverse = app.ask(app.Question(query="만해관에서 혜화관 정각교로 가는 길"))["route"]
    assert forward["campus_guide"]["using_mapped_bridge"]
    assert forward["source"] == "정각교 교내 경로"
    assert forward["mapped_access"]
    assert len(forward["paths"]) == 1
    assert forward["paths"][0] == reverse["paths"][0][::-1]
    assert all(option["status"] == "reference" and not option["paths"] for option in forward["alternatives"])
    assert forward["attribution"]["url"] == "https://www.openstreetmap.org/copyright"


def test_route_search_uses_only_local_paths_even_with_provider_keys(monkeypatch):
    monkeypatch.setenv("KAKAO_REST_API_KEY", "unused")
    monkeypatch.setenv("TMAP_APP_KEY", "unused")
    route = app.route_search("B28", "B23", mode="CAMPUS")
    assert route["source"] == "정각교 교내 경로"
    assert route["paths"]
    assert all(option["status"] == "reference" and not option["paths"] for option in route["alternatives"])


def test_campus_route_labels_unmapped_entrances_and_skips_dormitory(monkeypatch):
    monkeypatch.delenv("KAKAO_REST_API_KEY", raising=False)
    monkeypatch.delenv("TMAP_APP_KEY", raising=False)
    route = app.ask(app.Question(query="학술관에서 문화관 교내길"))["route"]
    assert route["source"] == "교내 보행로"
    assert route["mapped_access"] is False
    assert route["paths"][0]
    dorm = app.ask(app.Question(query="신공학관에서 남산학사 교내길"))["route"]
    assert dorm["status"] == "route_unavailable"
    assert dorm["campus_guide"]["indoor_option"]["restricted"]


def test_walk_network_does_not_cross_a_blocked_node_or_reverse_oneway():
    data = {
        "nodes": {"1": [127, 37], "2": [127.0001, 37], "3": [127.0002, 37], "4": [127.0003, 37]},
        "blocked_nodes": [3],
        "entrances": {"a": [1], "b": [2], "c": [4]},
        "ways": [{"id": 123, "nodes": [1, 2, 3, 4], "tags": {"highway": "footway", "oneway:foot": "yes"}}],
    }
    network = CampusWalkNetwork(data)
    assert network.route("a", "b", (127, 37), (127.0001, 37))
    assert network.route("b", "a", (127.0001, 37), (127, 37)) is None
    assert network.route("a", "c", (127, 37), (127.0003, 37)) is None

def test_walk_network_uses_mapped_sidewalk_instead_of_road_centerline():
    data = {
        "nodes": {"1": [127, 37], "2": [127.0001, 37], "3": [127.00005, 37.0001]},
        "blocked_nodes": [],
        "entrances": {"a": [1], "b": [2]},
        "ways": [
            {"id": 1, "nodes": [1, 2], "tags": {"highway": "service", "sidewalk": "both", "foot": "yes"}},
            {"id": 2, "nodes": [1, 3, 2], "tags": {"highway": "footway", "footway": "sidewalk"}},
        ],
    }
    network = CampusWalkNetwork(data)
    route = network.route("a", "b", (127, 37), (127.0001, 37))
    assert route["way_ids"] == [2]
    assert route["path"][1] == data["nodes"]["3"]
