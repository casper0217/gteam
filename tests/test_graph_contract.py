import json
from pathlib import Path

from dongguk_guide.graph import find_shortest_route


FIXTURE = Path(__file__).parent / "fixtures" / "campus_graph_directional.json"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_directional_fixture_has_two_edges_and_one_approved_transition():
    graph = load_fixture()

    assert graph["vertices"] == ["A", "B", "C"]
    assert len(graph["edges"]) == 2
    assert len(graph["verified_transitions"]) == 1


def test_approved_forward_transition_returns_a_to_b_to_c():
    result = find_shortest_route(load_fixture(), "A", "C")

    assert result is not None
    assert result["vertices"] == ["A", "B", "C"]
    assert result["edge_ids"] == ["edge-a-b", "edge-b-c"]
    assert result["directions"] == ["forward", "forward"]
    assert result["distance_m"] == 220


def test_reverse_route_is_not_returned_without_reverse_transition_approval():
    result = find_shortest_route(load_fixture(), "C", "A")

    assert result is None


def test_production_data_versions_and_building_vertices_match():
    project_root = Path(__file__).parents[1]
    buildings = json.loads((project_root / "data" / "buildings.json").read_text(encoding="utf-8"))
    graph = json.loads((project_root / "data" / "campus_graph.json").read_text(encoding="utf-8"))
    building_ids = [building["id"] for building in buildings["buildings"]]

    assert buildings["data_version"] == graph["data_version"]
    assert set(graph["vertices"]) == set(building_ids)
    assert graph["edges"] == []
    assert graph["verified_transitions"] == []
    assert "문이과대학 학사운영실" not in json.dumps(buildings, ensure_ascii=False)

