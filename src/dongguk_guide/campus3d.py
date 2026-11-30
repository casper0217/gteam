"""OpenStreetMap 요소를 3D 캠퍼스 편집기용 모델로 바꾸고, 지름길 데이터를 검사합니다."""

from __future__ import annotations

from typing import Iterable, Literal

from pydantic import BaseModel, Field, model_validator


def _ring(geometry: Iterable[dict]) -> list[list[float]]:
    return [[round(point["lat"], 7), round(point["lon"], 7)] for point in geometry]


def point_in_polygon(lat: float, lng: float, ring: list[list[float]]) -> bool:
    inside = False
    for k in range(len(ring)):
        (lat1, lng1), (lat2, lng2) = ring[k - 1], ring[k]
        if (lat1 > lat) != (lat2 > lat):
            cross = lng1 + (lat - lat1) * (lng2 - lng1) / (lat2 - lat1)
            if lng < cross:
                inside = not inside
    return inside


def _number(value) -> float | None:
    try:
        return float(str(value).replace("m", "").strip())
    except (TypeError, ValueError):
        return None


def _outlines(element: dict) -> list[list[list[float]]]:
    if element["type"] == "way":
        return [_ring(element.get("geometry", []))]
    rings = [_ring(member.get("geometry", [])) for member in element.get("members", [])
             if member.get("role") in ("outer", "") and member.get("geometry")]
    return [ring for ring in rings if len(ring) >= 3]


def build_campus_model(elements: list[dict], pins: list[dict]) -> dict:
    campus = [ring for e in elements if e.get("tags", {}).get("amenity") == "university"
              for ring in _outlines(e) if len(ring) >= 3]
    buildings, ways = [], []
    for element in elements:
        tags = element.get("tags", {})
        if "building" in tags or "building:part" in tags:
            for ring in _outlines(element):
                if len(ring) < 3:
                    continue
                lat = sum(p[0] for p in ring) / len(ring)
                lng = sum(p[1] for p in ring) / len(ring)
                inside = [pin for pin in pins if pin.get("latitude") and pin.get("longitude")
                          and point_in_polygon(float(pin["latitude"]), float(pin["longitude"]), ring)]
                levels = _number(tags.get("building:levels"))
                buildings.append({
                    "osm_id": f"{element['type']}/{element['id']}",
                    "name": tags.get("name:ko") or tags.get("name") or (inside[0]["name"] if inside else ""),
                    "campus_id": inside[0]["id"] if inside else None,
                    "campus_names": [pin["name"] for pin in inside],
                    "levels": int(levels) if levels else None,
                    "levels_underground": int(_number(tags.get("building:levels:underground")) or 0),
                    "height": _number(tags.get("height")),
                    "part": "building:part" in tags,
                    "on_campus": any(point_in_polygon(lat, lng, c) for c in campus),
                    "outline": ring,
                })
        elif "highway" in tags and element["type"] == "way" and element.get("geometry"):
            ways.append({
                "osm_id": f"way/{element['id']}",
                "highway": tags["highway"],
                "name": tags.get("name", ""),
                "layer": int(_number(tags.get("layer")) or 0),
                "bridge": tags.get("bridge") not in (None, "no"),
                "tunnel": tags.get("tunnel") not in (None, "no"),
                "indoor": tags.get("indoor") not in (None, "no"),
                "incline": tags.get("incline", ""),
                "points": _ring(element["geometry"]),
            })
    return {"campus": campus, "buildings": buildings, "ways": ways}


# ── 지름길 데이터 ────────────────────────────────────────────────────

NodeKind = Literal["entrance", "elevator", "stairs", "escalator", "bridge", "corridor", "outdoor", "landmark"]
EdgeKind = Literal["walk", "indoor", "stairs", "elevator", "escalator", "bridge", "ramp"]


class ShortcutNode(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    name: str = Field(default="", max_length=80)
    kind: NodeKind = "outdoor"
    building_id: str | None = Field(default=None, max_length=20)
    floor: str | None = Field(default=None, max_length=10)
    latitude: float = Field(ge=37.5, le=37.6)
    longitude: float = Field(ge=126.9, le=127.1)
    elevation_m: float = Field(default=0, ge=0, le=300, description="해발 높이(m)")
    note: str = Field(default="", max_length=300)


class ShortcutEdge(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    source: str
    target: str
    kind: EdgeKind = "walk"
    bidirectional: bool = True
    distance_m: float = Field(ge=0, le=5000)
    accessible: bool = False
    verification: Literal["draft", "verified"] = "draft"
    evidence: str = Field(default="", max_length=300)
    note: str = Field(default="", max_length=300)


class BuildingFloors(BaseModel):
    """OSM 층수가 없거나 틀린 건물을 바로잡는 값. 경사지라 1층 바닥 높이도 건물마다 다릅니다."""

    building_id: str = Field(min_length=1, max_length=20)
    levels: int = Field(ge=1, le=40)
    levels_underground: int = Field(default=0, ge=0, le=8)
    ground_elevation_m: float = Field(ge=0, le=300, description="1층 바닥 해발 높이(m)")
    note: str = Field(default="", max_length=300)


class ShortcutData(BaseModel):
    schema_version: Literal[1] = 1
    buildings: list[BuildingFloors] = Field(default_factory=list, max_length=200)
    nodes: list[ShortcutNode] = Field(default_factory=list, max_length=2000)
    edges: list[ShortcutEdge] = Field(default_factory=list, max_length=4000)

    @model_validator(mode="after")
    def check_references(self):
        building_ids = [b.building_id for b in self.buildings]
        if len(building_ids) != len(set(building_ids)):
            raise ValueError("건물 층 설정이 겹칩니다.")
        ids = [node.id for node in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("지점 ID가 겹칩니다.")
        edge_ids = [edge.id for edge in self.edges]
        if len(edge_ids) != len(set(edge_ids)):
            raise ValueError("연결 ID가 겹칩니다.")
        known = set(ids)
        for edge in self.edges:
            if edge.source not in known or edge.target not in known:
                raise ValueError(f"연결 {edge.id}가 없는 지점을 가리킵니다.")
            if edge.source == edge.target:
                raise ValueError(f"연결 {edge.id}의 양 끝이 같습니다.")
        return self
