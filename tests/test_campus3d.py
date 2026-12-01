import json

import pytest
from pydantic import ValidationError

from dongguk_guide import classic_app as guide_app
from dongguk_guide.campus3d import ShortcutData, build_campus_model, point_in_polygon

SQUARE = [{"lat": 37.558, "lon": 127.000}, {"lat": 37.558, "lon": 127.001},
          {"lat": 37.559, "lon": 127.001}, {"lat": 37.559, "lon": 127.000}]


def test_point_in_polygon():
    ring = [[p["lat"], p["lon"]] for p in SQUARE]
    assert point_in_polygon(37.5585, 127.0005, ring)
    assert not point_in_polygon(37.5595, 127.0005, ring)


def test_build_campus_model_links_buildings_to_campus_pins():
    elements = [
        {"type": "way", "id": 1, "tags": {"building": "university", "building:levels": "6"}, "geometry": SQUARE},
        {"type": "way", "id": 2, "tags": {"highway": "steps", "incline": "up"},
         "geometry": [{"lat": 37.558, "lon": 127.0}, {"lat": 37.5581, "lon": 127.0}]},
        {"type": "way", "id": 3, "tags": {"amenity": "university"},
         "geometry": [{"lat": 37.55, "lon": 126.99}, {"lat": 37.55, "lon": 127.01},
                      {"lat": 37.57, "lon": 127.01}, {"lat": 37.57, "lon": 126.99}]},
    ]
    pins = [{"id": "B28", "name": "혜화관", "latitude": "37.5585", "longitude": "127.0005"},
            {"id": "B24", "name": "법학관", "latitude": "37.5600", "longitude": "127.0005"}]
    model = build_campus_model(elements, pins)
    building = model["buildings"][0]
    assert building["campus_id"] == "B28" and building["name"] == "혜화관"
    assert building["levels"] == 6 and building["on_campus"]
    assert model["ways"][0]["highway"] == "steps" and len(model["campus"]) == 1


def shortcut(**edge):
    return {
        "nodes": [
            {"id": "n1", "kind": "elevator", "building_id": "B28", "floor": "1", "latitude": 37.5577, "longitude": 127.0018, "elevation_m": 60},
            {"id": "n2", "kind": "bridge", "building_id": "B28", "floor": "4", "latitude": 37.5578, "longitude": 127.0017, "elevation_m": 70.8},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2", "kind": "elevator", "distance_m": 11, **edge}],
    }


def test_shortcut_data_checks_references():
    assert ShortcutData.model_validate(shortcut()).edges[0].bidirectional
    with pytest.raises(ValidationError):
        ShortcutData.model_validate(shortcut(target="missing"))
    with pytest.raises(ValidationError):
        ShortcutData.model_validate(shortcut(target="n1"))


def test_save_and_load_shortcuts(tmp_path, monkeypatch):
    monkeypatch.setattr(guide_app, "SHORTCUTS", tmp_path / "campus_shortcuts.json")
    assert guide_app.get_shortcuts()["nodes"] == []
    result = guide_app.save_shortcuts(ShortcutData.model_validate(shortcut()))
    assert result == {"status": "saved", "nodes": 2, "edges": 1}
    saved = json.loads((tmp_path / "campus_shortcuts.json").read_text(encoding="utf-8"))
    assert saved["edges"][0]["kind"] == "elevator"
    assert guide_app.get_shortcuts()["nodes"][1]["floor"] == "4"


def test_campus_3d_data_has_terrain_buildings_and_references():
    data = guide_app.campus_3d_data()
    terrain = data["terrain"]
    assert len(terrain["heights"]) == terrain["rows"] * terrain["cols"]
    assert any(b["campus_id"] == "B22" for b in data["buildings"])  # 명진관
    assert data["passages"] and data["pins"]
    assert "OpenStreetMap" in data["attribution"]


def test_building_floor_settings_are_validated():
    data = ShortcutData.model_validate({**shortcut(), "buildings": [
        {"building_id": "B28", "levels": 6, "levels_underground": 1, "ground_elevation_m": 58.5}]})
    assert data.buildings[0].levels_underground == 1
    with pytest.raises(ValidationError):
        ShortcutData.model_validate({**shortcut(), "buildings": [
            {"building_id": "B28", "levels": 6, "ground_elevation_m": 58.5},
            {"building_id": "B28", "levels": 5, "ground_elevation_m": 58.5}]})
    with pytest.raises(ValidationError):
        ShortcutData.model_validate({**shortcut(), "buildings": [
            {"building_id": "B28", "levels": 0, "ground_elevation_m": 58.5}]})
