import json
import math
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from . import menus, route_advisor, shortcuts
from .campus_courses import reference_courses
from .classic_app import app as classic_app
from .classic_app import card_menu, floor_guide as classic_floor_guide
from .graph import find_shortest_route
from .osm_walk import CampusWalkNetwork, distance_m
from .unified_graph import UnifiedCampusGraph

DATA = Path(__file__).resolve().parents[2] / "data"
app = FastAPI(title="동국길잡이")
app.mount("/classic", classic_app)


def read(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


catalog = read("buildings.json")
sources = {item["id"]: item for item in read("sources.json")["sources"]}
snapshot = read("campus_map_snapshot.json")
campus_graph = read("campus_graph.json")
osm_data = read("campus_osm.json") if (DATA / "campus_osm.json").exists() else None
osm_network = CampusWalkNetwork(osm_data) if osm_data else None
access_survey = read("campus_access_survey.json")
corridor_survey = read("campus_corridor_survey.json")
indoor_access_data = read("indoor_access.json")
pedestrian_bridges_data = (
    read("campus_pedestrian_bridges.json")
    if (DATA / "campus_pedestrian_bridges.json").exists()
    else None
)
unified_graph = (
    UnifiedCampusGraph(snapshot, osm_data, indoor_access_data, access_survey, pedestrian_bridges_data)
    if osm_data
    else None
)
building_route_data = read("campus_building_routes.json")
campus_intel = read("campus_intelligence.json")
access_by_building = {row["building_id"]: row for row in access_survey["records"]}
intel_by_id: dict[str, dict[str, Any]] = {}
for _b in campus_intel["buildings"]:
    intel_by_id[_b["id"]] = _b
    if _b.get("catalog_id"):
        intel_by_id[_b["catalog_id"]] = _b

VALID_ROUTE_MODES = {"SHORTEST", "ACCESSIBLE", "BROAD_FIRST", "CAMPUS"}
CAMPUS_MODE_TERMS = ("교내길", "교내보행", "교내통로", "정각교로", "구름다리로", "연결통로로")
RESET_PHRASES = {"다시시작", "초기화", "처음부터", "리셋"}
ROUTE_KEYWORDS = ("가는길", "길찾기", "어떻게가", "경로", "길알려", "가고싶", "가려고", "까지가", "가려면")
INDOOR_ROUTE_TERMS = ("실내위주로", "비피해서", "비안맞고")
NEAREST_KEYWORDS = ("가까운", "가장가까이", "제일가까운")
MENU_KEYWORDS = ("학식", "식단", "오늘메뉴", "오늘밥", "상록원메뉴", "기숙사메뉴", "기숙사식당메뉴", "dflex메뉴", "디플렉스메뉴")
CORRECTION_PREFIXES = ("아니", "아니요", "아니오", "출발지", "출발은", "출발건물")


def normalize(value: str) -> str:
    return "".join(value.casefold().split())


def normalize_floor(value: str | None) -> str:
    if not value:
        return ""
    text = normalize(value)
    text = re.sub(r"^지하(\d+)층?$", r"b\1", text)
    text = re.sub(r"^b(\d+)층$", r"b\1", text)
    text = re.sub(r"^(\d+)층$", r"\1", text)
    return text


def _build_indexes():
    catalog_buildings: dict[str, dict[str, Any]] = {}
    facilities_by_id: dict[str, dict[str, Any]] = {}
    synonym_to_canonical: dict[str, str] = {}
    search_terms: set[str] = set()

    snapshot_by_name = {b["name"]: b for b in snapshot["buildings"]}
    snapshot_by_id = {b["id"]: b for b in snapshot["buildings"]}

    for building in catalog["buildings"]:
        catalog_buildings[building["id"]] = building
        pin = snapshot_by_name.get(building["name"], {})
        for facility in building["facilities"]:
            enriched = {
                **facility,
                "building_id": building["id"],
                "building_name": building["name"],
                "sources": [sources[key] for key in facility["source_refs"]],
                "latitude": pin.get("latitude"),
                "longitude": pin.get("longitude"),
            }
            facilities_by_id[facility["id"]] = enriched

            canonical = facility["name"]
            search_terms.add(canonical)
            if canonical.endswith("기") and len(canonical) >= 3:
                stem = canonical[:-1]
                search_terms.add(stem)
                synonym_to_canonical.setdefault(normalize(stem), canonical)
            for alias in facility["aliases"]:
                search_terms.add(alias)
                synonym_to_canonical.setdefault(normalize(alias), canonical)
            for service in facility["services"]:
                search_terms.add(service)
                synonym_to_canonical.setdefault(normalize(service), canonical)
                for token in service.split():
                    if len(token) >= 2:
                        search_terms.add(token)
                        synonym_to_canonical.setdefault(normalize(token), canonical)

    for card in snapshot["facilities"]:
        if card.get("name"):
            search_terms.add(card["name"])
        if card.get("category"):
            search_terms.add(card["category"])

    for intel_b in campus_intel["buildings"]:
        if intel_b.get("catalog_id") in catalog_buildings:
            continue
        pt = intel_b.get("point") or {}
        for floor_index, floor in enumerate(intel_b.get("floors", [])):
            for item_index, item in enumerate(floor.get("items", [])):
                facility_id = f"intel-{intel_b['id']}-{floor_index}-{item_index}"
                facilities_by_id[facility_id] = {
                    "id": facility_id, "name": item, "floor": floor.get("floor"),
                    "area": floor.get("area", "unspecified"), "aliases": [], "services": [],
                    "source_refs": [], "building_id": intel_b["id"], "building_name": intel_b["name"],
                    "sources": [{
                        "title": f"서울캠퍼스 캠퍼스맵 · {intel_b['name']}",
                        "url": intel_b.get("map_links", {}).get("school_detail", ""),
                    }],
                    "latitude": pt.get("latitude"), "longitude": pt.get("longitude"),
                }
                search_terms.add(item)
                for token in re.split(r"[\s()·/,]+", item):
                    if len(token) >= 2:
                        search_terms.add(token)

    for location in building_route_data["facility_locations"]:
        pin = snapshot_by_id[location["building_id"]]
        facilities_by_id[location["id"]] = {
            **location, "building_name": pin["name"], "area": "indoor", "services": [],
            "latitude": pin["latitude"], "longitude": pin["longitude"],
            "sources": [building_route_data["sources"][key] for key in location["source_refs"]],
        }
        search_terms.update([location["name"], *location["aliases"]])

    # Pre-sort building lookup entries by longest alias first, preferring catalog buildings.
    building_entries: list[tuple[int, int, str, dict[str, Any]]] = []
    for building in catalog["buildings"]:
        summary = {k: v for k, v in building.items() if k != "facilities"}
        intel_aliases = (intel_by_id.get(building["id"]) or {}).get("aliases", [])
        all_aliases = sorted(set(building["aliases"]) | set(intel_aliases))
        summary_with_aliases = {**summary, "aliases": all_aliases}
        for name in [building["name"], *all_aliases]:
            norm = normalize(name)
            if norm:
                building_entries.append((len(norm), 1, norm, summary_with_aliases))
    for building in snapshot["buildings"]:
        intel_aliases = (intel_by_id.get(building["id"]) or {}).get("aliases", [])
        summary = {**building, "aliases": intel_aliases}
        for name in [building["name"], *intel_aliases]:
            norm = normalize(name)
            if norm:
                building_entries.append((len(norm), 0, norm, summary))
    building_entries.sort(key=lambda item: (-item[0], -item[1], item[2]))

    # Parenthetical ambiguity pairs: e.g. "본관(남산홀)" vs facility "남산홀"
    ambiguity_rules: list[tuple[str, str, str, list[str]]] = []
    for building in catalog["buildings"]:
        match = re.search(r"\(([^)]+)\)", building["name"])
        if not match:
            continue
        paren_term = normalize(match.group(1))
        base_names = {
            normalize(re.sub(r"\([^)]*\)", "", building["name"])),
            *(normalize(a) for a in building["aliases"]),
        }
        base_names.discard("")
        for facility in building["facilities"]:
            if normalize(facility["name"]) == paren_term:
                ambiguity_rules.append(
                    (paren_term, building["id"], facility["id"], sorted(base_names))
                )

    return (
        catalog_buildings,
        facilities_by_id,
        synonym_to_canonical,
        search_terms,
        building_entries,
        ambiguity_rules,
        snapshot_by_name,
        snapshot_by_id,
    )


(
    CATALOG_BUILDINGS,
    FACILITIES_BY_ID,
    SYNONYM_MAP,
    SEARCH_TERMS,
    BUILDING_ENTRIES,
    AMBIGUITY_RULES,
    SNAPSHOT_BY_NAME,
    SNAPSHOT_BY_ID,
) = _build_indexes()


FACILITY_CARDS_BY_ID = {card["id"]: card for card in snapshot["facilities"]}


def _all_known_building_ids() -> set[str]:
    return set(CATALOG_BUILDINGS) | set(SNAPSHOT_BY_ID)


def _canonical_building_id(building_id: str) -> str:
    if building_id in CATALOG_BUILDINGS:
        return building_id
    snap = SNAPSHOT_BY_ID.get(building_id)
    if snap:
        for b in catalog["buildings"]:
            if b["name"] == snap["name"]:
                return b["id"]
    return building_id


def _building_name(building_id: str) -> str:
    if building_id in CATALOG_BUILDINGS:
        return CATALOG_BUILDINGS[building_id]["name"]
    if building_id in SNAPSHOT_BY_ID:
        return SNAPSHOT_BY_ID[building_id]["name"]
    if building_id in FACILITY_CARDS_BY_ID:
        return FACILITY_CARDS_BY_ID[building_id]["name"]
    return building_id


def _facility_summary(facility: dict[str, Any]) -> dict[str, Any]:
    return {
        "facility_id": facility["id"],
        "name": facility["name"],
        "floor": facility["floor"],
        "area": facility["area"],
    }


def _format_location(facility: dict[str, Any]) -> str:
    parts = [
        facility["building_name"],
        facility["floor"] or ("옥외" if facility["area"] == "outdoor" else ""),
        "야외" if facility["floor"] and facility["area"] == "outdoor" else "",
        facility.get("location_detail") or "",
    ]
    return " ".join(part for part in parts if part)


class ChatState(BaseModel):
    intent: str | None = None
    current_building_id: str | None = None
    destination_building_id: str | None = None
    facility_id: str | None = None
    pending_slot: str | None = None
    candidate_ids: list[str] = Field(default_factory=list)
    start_floor: str | None = Field(default=None, max_length=24)
    end_floor: str | None = Field(default=None, max_length=24)
    route_mode: str = "SHORTEST"
    facility_query: str | None = Field(default=None, max_length=100)


class Question(BaseModel):
    query: str = Field(min_length=1, max_length=100)
    state: ChatState | None = None
    selected_id: str | None = None
    route_to_id: str | None = Field(default=None, max_length=100)
    latitude: float | None = Field(default=None, ge=37.54, le=37.58)
    longitude: float | None = Field(default=None, ge=126.98, le=127.02)
    prompt_floor_if_unknown: bool = False


class RouteRequest(BaseModel):
    start_building_id: str = Field(min_length=1, max_length=100)
    end_building_id: str = Field(min_length=1, max_length=100)
    facility_id: str | None = None
    mode: str = "SHORTEST"
    start_floor: str | None = Field(default=None, max_length=24)
    end_floor: str | None = Field(default=None, max_length=24)


class RouteSelectRequest(BaseModel):
    start_building_id: str = Field(min_length=1, max_length=100)
    end_building_id: str = Field(min_length=1, max_length=100)
    route_key: str = Field(min_length=1, max_length=64)


class EntranceSurveyUpdate(BaseModel):
    building_id: str = Field(min_length=1, max_length=50)
    entrance_latitude: float = Field(ge=37.54, le=37.58)
    entrance_longitude: float = Field(ge=126.98, le=127.02)
    entrance_label: str = Field(min_length=1, max_length=120)
    step_free: bool | None = None
    currently_open: bool | None = None
    access_notes: str | None = Field(default=None, max_length=400)
    usable_as_route_node: bool = True


def _validate_state(raw: ChatState | None) -> ChatState:
    if raw is None:
        return ChatState()
    known_buildings = _all_known_building_ids()
    known_places = known_buildings | set(FACILITIES_BY_ID)
    current_id = raw.current_building_id if raw.current_building_id in known_buildings else None
    dest_id = (
        raw.destination_building_id
        if raw.destination_building_id in known_buildings or raw.destination_building_id in FACILITY_CARDS_BY_ID
        else None
    )
    fac_id = raw.facility_id if raw.facility_id in FACILITIES_BY_ID else None
    candidates = [cid for cid in raw.candidate_ids if cid in known_places]
    pending = raw.pending_slot if raw.pending_slot in {"place_candidate", "current_building_id", "start_floor", None} else None
    if pending == "place_candidate" and not candidates:
        pending = None
    intent = raw.intent if raw.intent in {"facility_lookup", "route_search", "nearest_facility", None} else None
    return ChatState(
        intent=intent,
        current_building_id=current_id,
        destination_building_id=dest_id,
        facility_id=fac_id,
        pending_slot=pending,
        candidate_ids=candidates,
        start_floor=_extract_floor(raw.start_floor or "") if current_id else None,
        end_floor=_extract_floor(raw.end_floor or ""),
        route_mode=raw.route_mode if raw.route_mode in VALID_ROUTE_MODES else "SHORTEST",
        facility_query=raw.facility_query,
    )


def _candidate_descriptors(candidate_ids: list[str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for cid in candidate_ids:
        if cid in CATALOG_BUILDINGS:
            items.append({"id": cid, "type": "building", "label": f"{CATALOG_BUILDINGS[cid]['name']} (건물)"})
        elif cid in SNAPSHOT_BY_ID:
            items.append({"id": cid, "type": "building", "label": f"{SNAPSHOT_BY_ID[cid]['name']} (건물)"})
        elif cid in FACILITIES_BY_ID:
            fac = FACILITIES_BY_ID[cid]
            loc = _format_location(fac)
            items.append({"id": cid, "type": "facility", "label": f"{fac['name']} ({loc} 시설)"})
    return items


@app.get("/campus/buildings")
def buildings():
    return [
        {key: value for key, value in item.items() if key != "facilities"}
        for item in catalog["buildings"]
    ]


def _destination_services(building_id: str) -> list[dict[str, Any]]:
    building_id = _canonical_building_id(building_id)
    if building_id not in _all_known_building_ids():
        return []
    building_name = _building_name(building_id)
    building_names = {building_name, building_name.split("(")[0].strip()}
    location_prefix = re.compile(
        r"^(?:" + "|".join(re.escape(name) for name in sorted(building_names, key=len, reverse=True))
        + r")(?=\s|\(|$)"
    )
    services = []
    for card in snapshot["facilities"]:
        description = card.get("description") or ""
        location = re.search(r"^\s*📍?\s*위치\s*:\s*([^\r\n]+)", description, re.MULTILINE)
        place = location[1].strip() if location else description.split("\n", 1)[0].strip()
        if location_prefix.match(place) and (location or _extract_floor(place)):
            name = card["category"] if normalize(card["name"]) == normalize(place) else card["name"]
            services.append({
                "id": card["id"], "name": name, "category": card["category"],
                "location": place, "description": description,
                "source_url": card["source_url"], "has_menu": card["id"] in menus.CARD_SOURCES,
            })
    known_locations = {(normalize(s["name"]), _extract_floor(s["location"])) for s in services}
    for facility in FACILITIES_BY_ID.values():
        if facility["building_id"] != building_id:
            continue
        if (normalize(facility["name"]), _extract_floor(facility["floor"] or "")) in known_locations:
            continue
        services.append({
            "id": facility["id"], "name": facility["name"], "category": "교내 시설",
            "location": _format_location(facility), "description": " · ".join(facility["services"]),
            "source_url": None, "has_menu": False,
        })
    return services


def _destination_service_reply(query: str, state: ChatState) -> dict[str, Any] | None:
    building_id = state.destination_building_id
    if state.intent != "route_search" or state.pending_slot or not building_id:
        return None
    phrase = normalize(query)
    term = _facility_term(phrase, None)
    if any(word in phrase for word in ("프린트", "프린터", "인쇄", "출력")):
        term = "프린터기"
    elif any(word in phrase for word in ("학식", "식당", "식단", "오늘메뉴", "오늘밥")):
        term = "식당"
    if not term:
        return None
    token = normalize(SYNONYM_MAP.get(normalize(term), term))
    matches = []
    for service in _destination_services(building_id):
        facility = FACILITIES_BY_ID.get(service["id"], {})
        fields = [service["name"], service["category"], *facility.get("aliases", []), *facility.get("services", [])]
        if any(token in normalize(field or "") for field in fields):
            matches.append(service)
    name = _building_name(building_id)
    if not matches:
        return chat_response(f"{name}에서 등록된 {term} 정보를 찾지 못했어요.", state=state, intent="facility_lookup")
    message = f"{name}의 {term} 위치입니다. " + ", ".join(dict.fromkeys(item["location"] for item in matches))
    if token == "프린터기" and not any(re.search(r"\d[\d,]*\s*원|[￦₩]\s*\d", item["description"]) for item in matches):
        message += "\n인쇄 가격은 확인된 자료가 없습니다."
    answer = chat_response(message, state=state, intent="facility_lookup")
    answer["destination_services"] = {"building_id": building_id, "title": f"{name} {term} 안내", "options": matches}
    return answer


@app.get("/campus/buildings/{building_id}/services/{service_id}")
def destination_service(building_id: str, service_id: str):
    selected = next((item for item in _destination_services(building_id) if item["id"] == service_id), None)
    if selected is None:
        raise HTTPException(404, "이 건물에 등록된 서비스가 아닙니다.")
    menu = card_menu(service_id) if selected["has_menu"] else None
    if menu:
        menu = dict(menu)
        if menu.get("image_url"):
            menu["image_url"] = "/classic" + menu["image_url"]
        if not menu.get("source_url"):
            source, _ = menus.CARD_SOURCES[service_id]
            menu["source_url"] = {
                "coop": menus.COOP_WEEK_URL, "dorm": menus.DORM_LIST_URL, "dflex": menus.DFLEX_LIST_URL,
            }[source]
    return {"service": selected, "menu": menu}


@app.get("/facilities/search")
def search(
    q: str = Query(default="", max_length=100),
    building_id: str | None = None,
    floor: str | None = None,
):
    term = normalize(q)
    target_floor = normalize_floor(floor) if floor else ""
    building_id = _canonical_building_id(building_id) if building_id else None
    canonical_term = normalize(SYNONYM_MAP.get(term, ""))
    results = []
    for facility in FACILITIES_BY_ID.values():
        if building_id and facility["building_id"] != building_id:
            continue
        if target_floor and normalize_floor(facility["floor"]) != target_floor:
            continue
        fields = [facility["name"], *facility["aliases"], *facility["services"]]
        if term and not (
            any(term in normalize(field) for field in fields)
            or (canonical_term and canonical_term in normalize(facility["name"]))
        ):
            continue
        results.append(dict(facility))

    cards = []
    if term and not building_id and not floor:
        card_term = normalize(SYNONYM_MAP.get(term, term))
        cards = [
            card
            for card in snapshot["facilities"]
            if any(
                card_term in normalize(card[key] or "")
                for key in ("name", "category", "description")
            )
        ]
    return {
        "data_version": catalog["data_version"],
        "facilities": results,
        "campus_map_cards": cards,
    }


@app.get("/", response_class=HTMLResponse)
def home():
    return Path(__file__).with_name("search.html").read_text(encoding="utf-8")


@app.get("/assets/route-mascot.png")
def route_mascot_image():
    return FileResponse(Path(__file__).with_name("route-mascot.png"), media_type="image/png")


@app.get("/campus/pins")
def campus_pins():
    return [
        {key: b[key] for key in ("id", "name", "map_no", "latitude", "longitude")}
        for b in snapshot["buildings"]
    ]


@app.get("/map/config")
def map_config():
    return {
        "javascript_key": os.getenv("KAKAO_JAVASCRIPT_KEY", "").strip(),
        "providers": {
            "kakao_js": bool(os.getenv("KAKAO_JAVASCRIPT_KEY", "").strip()),
            "kakao_rest": bool(os.getenv("KAKAO_REST_API_KEY", "").strip()),
            "tmap": bool(os.getenv("TMAP_APP_KEY", "").strip()),
            "naver": bool(os.getenv("NAVER_MAP_CLIENT_ID", "").strip()),
            "openai": bool(os.getenv("OPENAI_API_KEY", "").strip()),
        },
    }


def chat_response(
    message: str,
    *,
    state: ChatState | None = None,
    intent: str | None = None,
    facilities: list[dict[str, Any]] | None = None,
    campus_map_cards: list[dict[str, Any]] | None = None,
    route: dict[str, Any] | None = None,
    clarification: dict[str, Any] | None = None,
    start_id: str = "",
    mode: str = "SHORTEST",
) -> dict[str, Any]:
    active_state = state or ChatState()
    return {
        "data_version": catalog["data_version"],
        "intent": intent or active_state.intent,
        "message": message,
        "state": active_state.model_dump(),
        "clarification": clarification,
        "facilities": facilities or [],
        "campus_map_cards": campus_map_cards or [],
        "route": route,
        "start_id": start_id,
        "mode": mode,
    }


def resolve_building(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    for _, _, norm_name, summary in BUILDING_ENTRIES:
        if norm_name in text:
            return summary
    return None


def _detect_ambiguity(phrase: str) -> tuple[str, str] | None:
    for paren_term, building_id, facility_id, base_names in AMBIGUITY_RULES:
        if paren_term in phrase and not any(base in phrase for base in base_names):
            return building_id, facility_id
    return None


def _match_candidate_selection(
    query: str, selected_id: str | None, candidate_ids: list[str]
) -> str | None:
    if selected_id and selected_id in candidate_ids:
        return selected_id
    phrase = normalize(query)
    if phrase in {"1", "첫번째", "1번"} and len(candidate_ids) >= 1:
        return candidate_ids[0]
    if phrase in {"2", "두번째", "2번"} and len(candidate_ids) >= 2:
        return candidate_ids[1]
    for cid in candidate_ids:
        if normalize(cid) == phrase:
            return cid
    # Match by type hint ("건물" vs "시설"/"층") or explicit name
    for cid in candidate_ids:
        if cid in FACILITIES_BY_ID:
            fac = FACILITIES_BY_ID[cid]
            if any(hint in phrase for hint in ("시설", "층", normalize(fac["floor"] or ""))) and normalize(fac["floor"] or ""):
                return cid
        elif cid in _all_known_building_ids():
            if "건물" in phrase:
                return cid
            b = CATALOG_BUILDINGS.get(cid) or SNAPSHOT_BY_ID.get(cid)
            if b:
                aliases = b.get("aliases", [])
                if any(normalize(a) in phrase for a in aliases):
                    return cid
    return None


def _extract_floor(text: str) -> str | None:
    if not text:
        return None
    m = re.search(r"지하\s*(\d+)\s*층?", text)
    if m:
        return f"B{m.group(1)}층"
    m = re.search(r"[bB](\d+)\s*층?", text)
    if m:
        return f"B{m.group(1)}층"
    m = re.search(r"(\d+)\s*층", text)
    if m:
        return f"{m.group(1)}층"
    return None


def _distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    rad = math.pi / 180.0
    dy = (lat2 - lat1) * rad
    dx = (lng2 - lng1) * rad * math.cos(lat1 * rad)
    return 6371000.0 * math.hypot(dx, dy)


def _valid_line(points: Any) -> bool:
    return isinstance(points, (list, tuple)) and len(points) >= 2 and all(
        isinstance(point, (list, tuple)) and len(point) == 2
        and type(point[0]) in (int, float) and -180 <= point[0] <= 180
        and type(point[1]) in (int, float) and -90 <= point[1] <= 90
        for point in points
    ) and any(point != points[0] for point in points[1:])


def _positive_distance(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _same_route_point(first: list[float], second: list[float]) -> bool:
    return _distance_m(first[1], first[0], second[1], second[0]) <= 1


def _join_route_paths(paths: list[list[list[float]]]) -> list[list[list[float]]]:
    """같은 접점의 좌표만 합칩니다. 떨어진 구간 사이에는 새 선을 만들지 않습니다."""
    joined: list[list[list[float]]] = []
    for points in paths:
        if not _valid_line(points):
            continue
        if joined and _same_route_point(joined[-1][-1], points[0]):
            joined[-1].extend(points[1:])
        else:
            joined.append(list(points))
    return joined


def _route_geometry(paths: list[list[list[float]]]) -> dict[str, Any] | None:
    if len(paths) == 1:
        return {"type": "LineString", "coordinates": paths[0]}
    if paths:
        return {"type": "MultiLineString", "coordinates": paths}
    return None


def _best_building_point(building_id: str) -> tuple[float, float, str] | None:
    """경로에 쓸 수 있는 조사 출입구 또는 학교 대표점을 반환합니다."""
    intel = intel_by_id.get(building_id)
    if intel:
        rv = intel.get("roadview_survey") or {}
        ep = rv.get("entrance_point")
        if (
            ep and ep.get("latitude") and ep.get("longitude")
            and rv.get("usable_as_route_node") is True and rv.get("currently_open") is not False
        ):
            return float(ep["latitude"]), float(ep["longitude"]), "조사된 출입문"
        pt = intel.get("point")
        if pt and pt.get("latitude") and pt.get("longitude"):
            return float(pt["latitude"]), float(pt["longitude"]), "학교 대표 좌표"
    snap = SNAPSHOT_BY_ID.get(building_id) or FACILITY_CARDS_BY_ID.get(building_id)
    if snap and snap.get("latitude") and snap.get("longitude"):
        return float(snap["latitude"]), float(snap["longitude"]), "학교 대표 좌표"
    return None


def _access_sources(record: dict[str, Any]) -> list[dict[str, str]]:
    sources = indoor_access_data.get("sources", {})
    return [sources[ref] for ref in record.get("source_refs", []) if ref in sources]


def _connection_notes(connection: dict[str, Any]) -> list[str]:
    notes = list(connection.get("notes", []))
    if connection.get("access_note"):
        notes.insert(0, connection["access_note"])
    floors = connection.get("floor_connections", [])
    if floors:
        by_floor = " · ".join(f"{row['floor']} {row['access_note']}" for row in floors)
        notes.append(f"{floors[0]['building']} 층별 연결통로 · {by_floor}")
    return notes


def _elevator_text(elevator: dict[str, Any]) -> str:
    count = elevator.get("count")
    stops = elevator.get("stops")
    summary = f"{elevator['building']} 엘리베이터"
    if count is not None:
        summary += f" {count}대"
    if stops:
        summary += f" · 안내된 정차층 {' · '.join(stops)}"
    return " / ".join([summary, *elevator.get("notes", [])])


def _walk_title(walk: dict[str, Any]) -> str:
    return " → ".join([walk["from"]["name"], *walk["via"], walk["to"]["name"]])


def _walk_reference(walk: dict[str, Any]) -> dict[str, Any]:
    return {"title": _walk_title(walk), "text": walk["text"], "sources": _access_sources(walk)}


def _documented_walk_for_text(phrase: str) -> dict[str, Any] | None:
    def mentions(place: dict[str, Any], text: str) -> bool:
        requested = re.search(r"(\d+)번출구", text)
        documented = re.search(r"(\d+)번출구", normalize(place["name"]))
        if requested and documented and requested[1] != documented[1]:
            return False
        return any(normalize(name) in text for name in [place["name"], *place["aliases"]])

    for separator in ("에서", "부터", "→", "->"):
        origin, split, target = phrase.partition(separator)
        if not split:
            continue
        for walk in indoor_access_data.get("documented_walks", []):
            a, b = walk["from"], walk["to"]
            if a["building_id"] and b["building_id"]:
                continue
            if mentions(a, origin) and mentions(b, target):
                return _walk_reference(walk)
    return None


def _find_indoor_shortcut(start_name: str, end_name: str) -> dict[str, Any] | None:
    for conn in indoor_access_data.get("connections", []):
        if {conn["from"], conn["to"]} == {start_name, end_name}:
            return conn
    return None


def _indoor_route_option(
    shortcut: dict[str, Any],
    start_name: str,
    end_name: str,
    start_floor: str | None,
    end_floor: str | None,
    mode: str,
    facility_outdoors: bool,
) -> dict[str, Any]:
    forward = shortcut["from"] == start_name
    from_floor = shortcut["from_floor"] if forward else shortcut["to_floor"]
    to_floor = shortcut["to_floor"] if forward else shortcut["from_floor"]
    from_label = f"{start_name} {from_floor or '(연결층 미확인)'}"
    to_label = f"{end_name} {to_floor or '(연결층 미확인)'}"
    directions = []
    restricted = shortcut.get("access") == "restricted"
    if not restricted and from_floor and start_floor != from_floor:
        origin = f"{start_floor}에서 " if start_floor else ""
        directions.append(f"{start_name} {origin}{from_floor} 연결층으로 이동하세요. 건물 내 동선 확인 필요.")
    directions.append(f"{from_label} → {to_label} · {shortcut['kind']}")
    if not restricted and to_floor and end_floor and to_floor != end_floor:
        directions.append(f"{end_name} {to_floor}에서 {end_floor}까지 건물 내 동선 확인 필요.")
    if facility_outdoors:
        directions.append("연결층에서 야외 시설까지 동선 확인 필요.")
    if not from_floor or not to_floor:
        directions.append("연결층이 미확인인 쪽은 현장 표지판에서 확인하세요.")
    directions.extend(_connection_notes(shortcut))
    if shortcut.get("step_free") is not True:
        directions.append("무계단 통행 확인 필요." if shortcut.get("step_free") is None else "무계단 통행 불가.")
    directions.append("통로 개방 여부와 정확한 위치는 현장 확인이 필요합니다.")

    geometry = shortcut.get("geometry") or {}
    points = geometry.get("coordinates") if geometry.get("type") == "LineString" else None
    distance = shortcut.get("distance_m")
    usable = (
        not restricted and shortcut.get("verification") == "verified" and shortcut.get("currently_open") is True
        and _valid_line(points) and _positive_distance(distance)
    )
    if usable:
        directions[-1] = "통로 이용 가능 여부는 현장 표지판도 확인하세요."

    return {
        "kind": shortcut["kind"],
        "from_floor": from_floor,
        "to_floor": to_floor,
        "from_label": from_label,
        "to_label": to_label,
        "label": f"{from_label} → {to_label} · {shortcut['kind']}",
        "preferred": bool(
            usable and from_floor and to_floor and start_floor == from_floor and end_floor == to_floor
            and not facility_outdoors
            and (mode in {"SHORTEST", "CAMPUS"} or (mode == "ACCESSIBLE" and shortcut.get("step_free") is True))
        ),
        "directions": directions,
        "sources": _access_sources(shortcut),
        "restricted": restricted,
        "path": (points if forward else points[::-1]) if usable else None,
        "distance_m": distance if usable else None,
    }


def _landmarks_along_paths(
    paths: list[list[list[float]]], exclude_ids: set[str], threshold_m: float = 48.0
) -> list[dict[str, Any]]:
    """보행 경로선의 좌표 근처에 있는 건물·장소를 찾습니다."""
    coords = [pt for seg in paths for pt in seg if len(pt) >= 2]
    if len(coords) < 2:
        return []
    hits: list[tuple[int, float, dict[str, Any]]] = []
    for intel_b in campus_intel["buildings"]:
        if intel_b["id"] in exclude_ids or intel_b.get("catalog_id") in exclude_ids:
            continue
        pt = intel_b.get("point")
        if not pt or pt.get("latitude") is None or pt.get("longitude") is None:
            continue
        blat, blng = float(pt["latitude"]), float(pt["longitude"])
        best_idx = -1
        best_dist = threshold_m + 1.0
        for idx, (lng, lat) in enumerate(coords):
            d = _distance_m(blat, blng, float(lat), float(lng))
            if d < best_dist:
                best_dist = d
                best_idx = idx
        if best_idx >= 0 and best_dist <= threshold_m:
            hits.append((
                best_idx,
                best_dist,
                {
                    "id": intel_b["id"],
                    "name": intel_b["name"],
                    "map_no": intel_b["map_no"],
                    "latitude": blat,
                    "longitude": blng,
                },
            ))
    hits.sort(key=lambda item: (item[0], item[1]))
    seen: set[str] = set()
    ordered: list[dict[str, Any]] = []
    for _, _, item in hits:
        if item["id"] not in seen:
            seen.add(item["id"])
            ordered.append(item)
    return ordered[:6]


def _route_roadview_point(
    role: str,
    name: str,
    lat: float,
    lng: float,
    label: str,
    intel: dict[str, Any] | None,
) -> dict[str, Any]:
    point = {"role": role, "name": name, "lat": lat, "lng": lng, "label": label}
    survey = (intel or {}).get("roadview_survey") or {}
    url = urlsplit(survey.get("roadview_url") or "")
    if url.hostname != "map.kakao.com" or not url.path.startswith("/link/roadview/"):
        return point
    coordinates = url.path.rsplit("/", 1)[-1].split(",")
    if len(coordinates) == 2:
        try:
            view_lat, view_lng = map(float, coordinates)
        except ValueError:
            return point
        if -90 <= view_lat <= 90 and -180 <= view_lng <= 180:
            point.update(view_lat=view_lat, view_lng=view_lng)
    return point


def _enrich_route_with_campus_intel(
    route: dict[str, Any],
    start_id: str,
    end_id: str,
    *,
    start_floor: str | None = None,
    end_floor: str | None = None,
    mode: str = "SHORTEST",
    allow_indoor_switch: bool = True,
) -> dict[str, Any]:
    """지도 경로와 학교 연결 통로 안내를 구성합니다."""
    start_intel = intel_by_id.get(start_id)
    end_intel = intel_by_id.get(end_id)
    start_name = start_intel["name"] if start_intel else _building_name(start_id)
    end_name = end_intel["name"] if end_intel else _building_name(end_id)

    destination = route.get("destination") or {}
    end_floor = end_floor or _extract_floor(destination.get("floor") or "")
    steps: list[dict[str, str]] = []
    reported = route.get("reported_route")
    shortcut = _find_indoor_shortcut(start_name, end_name)
    indoor = (
        _indoor_route_option(
            shortcut, start_name, end_name, start_floor, end_floor, mode,
            destination.get("area") == "outdoor",
        )
        if shortcut else None
    )
    documented_walks = [
        _walk_reference(walk) for walk in indoor_access_data.get("documented_walks", [])
        if (walk["from"]["building_id"], walk["to"]["building_id"])
        == ((start_intel or {}).get("id", start_id), (end_intel or {}).get("id", end_id))
    ]
    using_measured_indoor = bool(
        allow_indoor_switch and indoor and indoor["preferred"]
        and (route.get("distance_m") is None or indoor["distance_m"] <= route["distance_m"])
    )
    mapped_ways = set((shortcut or {}).get("mapped_path", {}).get("way_ids", []))
    mapped_bridge = bool(indoor and mapped_ways and mapped_ways.issubset(route.get("osm_way_ids", [])))
    using_indoor = using_measured_indoor or mapped_bridge
    if using_measured_indoor:
        route = {
            **route, "status": "ok", "source": "교내 연결 통로",
            "paths": [indoor["path"]], "geometry": _route_geometry([indoor["path"]]),
            "distance_m": indoor["distance_m"], "guidance": [],
            "message": f"{indoor['label']} · {indoor['distance_m']:g}m",
        }
    if route.get("status") == "route_unavailable" and (indoor or documented_walks):
        route = {**route, "message": route["message"] + " 아래에 학교 자료의 연결 동선을 정리했어요."}
    has_outdoor_route = route.get("status") == "ok" and not using_indoor and not reported
    if reported:
        if start_floor:
            steps.append({
                "phase": "현재 층",
                "text": f"{start_name} {start_floor}에서 남쪽 길에 닿는 내부 이동과 출구 층은 확인 필요.",
            })
        steps.extend(reported["stages"])
        if destination:
            steps.append({
                "phase": "목적 시설",
                "text": f"{end_name} {end_floor or destination.get('floor') or ''} · {destination['name']}",
            })
        elif end_floor:
            steps.append({"phase": "도착 층", "text": f"{end_name} {end_floor} · 해당 층까지 내부 이동 확인 필요."})
        else:
            steps.append({"phase": "식당 위치", "text": "학생식당은 상록원 2층, 교직원식당은 3층이에요."})
    elif using_indoor:
        steps.extend({"phase": "건물 연결 통로", "text": text} for text in indoor["directions"] if text != indoor["label"])
    elif route.get("status") == "same_building":
        if end_floor and start_floor != end_floor:
            steps.append({"phase": "건물 내 이동", "text": f"{end_name} {end_floor}까지 내부 동선 확인 필요."})
    else:
        start_location = f"{start_name} {start_floor}" if start_floor else start_name
        text = f"{start_location}에서 야외 출입구를 확인하세요."
        if start_floor:
            text += " 해당 층에서 출입구까지의 내부 동선 확인 필요."
        start_survey = (start_intel or {}).get("roadview_survey") or {}
        if start_survey.get("entrance_label"):
            text += f" 출입구 조사 참고: {start_survey['entrance_label']}."
        steps.append({"phase": "출발", "text": text})

    exclude = {start_id, end_id}
    landmarks = _landmarks_along_paths(route.get("paths") or [], exclude) if has_outdoor_route else []
    if landmarks:
        steps.append({
            "phase": "경로 주변 장소",
            "text": " · ".join(item["name"] for item in landmarks),
        })
    if has_outdoor_route and start_intel and end_intel:
        end_corridors = {corr["id"] for corr in end_intel.get("aerial_corridors", [])}
        for corr in start_intel.get("aerial_corridors", []):
            if corr["id"] in end_corridors:
                steps.append({
                    "phase": "두 건물 주변 관찰",
                    "text": f"{corr['name']} · {corr['ground_observation']}",
                })
                break
    if has_outdoor_route and route.get("guidance"):
        steps.append({
            "phase": "세부 보행 안내",
            "text": "\n".join(f"{i + 1}. {g}" for i, g in enumerate(route["guidance"][:8])),
        })
    if has_outdoor_route:
        end_parts = [f"{end_name} 도착"]
        if end_floor:
            end_parts.append(f"{end_floor}까지 내부 동선 확인 필요")
        if destination:
            end_parts.append(f"목적 시설: {destination['name']}")
        arrival_survey = (end_intel or {}).get("roadview_survey") or {}
        if arrival_survey.get("entrance_label"):
            end_parts.append(f"출입구 조사 참고: {arrival_survey['entrance_label']}")
        steps.append({"phase": "도착", "text": " · ".join(end_parts)})

    floor_notes = [
        _elevator_text(elevator) for elevator in indoor_access_data.get("elevators", [])
        if elevator["building"] in {start_name, end_name}
    ]
    if floor_notes:
        steps.append({"phase": "엘리베이터 참고", "text": "\n".join(floor_notes)})
    if indoor and not using_indoor:
        steps.append({"phase": "건물 연결 통로", "text": indoor["label"]})

    s_pt = _best_building_point(start_id)
    e_pt = _best_building_point(end_id)
    building_locations = {
        role: {"name": name, "lat": point[0], "lng": point[1]}
        for role, name, point in (("start", start_name, s_pt), ("end", end_name, e_pt)) if point
    }
    access_offsets = {}
    paths = route.get("paths") or []
    path_sections = [section for section in paths if _valid_line(section)]
    if has_outdoor_route and path_sections:
        for role, point in (("start", path_sections[0][0]), ("end", path_sections[-1][-1])):
            location = building_locations.get(role)
            if not location or route.get(f"{role}_access") is True:
                continue
            meters = round(_distance_m(location["lat"], location["lng"], point[1], point[0]))
            if meters >= 30:
                access_offsets[role] = meters
    missing_access = [
        building_locations[role]["name"] for role in ("start", "end")
        if role in building_locations and route.get(f"{role}_access") is False
    ]
    if route.get("status") == "route_unavailable" and mode != "ACCESSIBLE":
        steps.insert(0, {"phase": "동선 조사", "text": (
            "인도·계단·연결 통로가 양쪽 출입구까지 이어지는지 확인이 필요해요."
        )})
    for role, intel in (("start", start_intel), ("end", end_intel)):
        if not intel or (route.get(f"{role}_access") is not False and route.get("status") != "route_unavailable"):
            continue
        survey = access_by_building.get(intel["id"]) or {}
        observation = survey.get("approach_observation")
        if observation:
            date = survey.get("capture_month_as_displayed")
            label = f"{intel['name']} 거리뷰" + (f" ({date} 촬영)" if date else "")
            notes = survey.get("access_notes")
            steps.append({"phase": "출입구 주변 조사", "text": f"{label} · {observation}" + (f" {notes}" if notes else "")})
    if missing_access:
        steps.insert(0, {"phase": "출입구 연결 확인", "text": (
            f"{'·'.join(missing_access)}에서 표시된 보행선까지 이어지는 출입구와 실제 연결로가 필요해요."
        )})
    if access_offsets:
        parts = []
        for role, meters in access_offsets.items():
            label = "시작" if role == "start" else "종료"
            parts.append(f"{building_locations[role]['name']}의 지도 위치와 보행선 {label}점이 약 {meters}m 떨어져 있어요.")
        steps.insert(0, {"phase": "출입구 접근 확인", "text": " ".join(parts) + " 건물과 보행선 사이 연결은 확인 필요."})
    roadview_points = []
    if reported and path_sections:
        checkpoints = [(f"구간 {index + 1} 시작", section[0]) for index, section in enumerate(path_sections)]
        arrival = reported.get("arrival_reference")
        if arrival:
            checkpoints.append(("상록원 임시 도착점", arrival))
        roadview_points = [
            _route_roadview_point("조사 지점", label, point[1], point[0], label + " 주변 거리뷰", None)
            for label, point in checkpoints
        ]
    if s_pt and not reported:
        roadview_points.append(_route_roadview_point(
            "출발", start_name, s_pt[0], s_pt[1], f"출발 · {start_name} ({s_pt[2]})", start_intel,
        ))
    for lm in landmarks[:2]:
        roadview_points.append(_route_roadview_point(
            "주변", lm["name"], lm["latitude"], lm["longitude"], f"주변 · {lm['name']}",
            intel_by_id.get(lm["id"]),
        ))
    if e_pt and not reported and (route.get("status") != "same_building" or not s_pt):
        roadview_points.append(_route_roadview_point(
            "도착", end_name, e_pt[0], e_pt[1], f"도착 · {end_name} ({e_pt[2]})", end_intel,
        ))

    return {
        **route,
        "campus_guide": {
            "start_name": start_name,
            "end_name": end_name,
            "start_floor": start_floor,
            "end_floor": end_floor,
            "indoor_shortcut": shortcut,
            "indoor_option": indoor,
            "documented_walks": documented_walks,
            "using_indoor": using_indoor,
            "using_mapped_bridge": mapped_bridge,
            "steps": steps,
            "landmarks": landmarks,
            "building_locations": building_locations,
            "access_offsets_m": access_offsets,
            "roadview_points": roadview_points,
        },
    }


def _reported_campus_route(
    start: str, end: str, destination: dict[str, Any] | None,
) -> dict[str, Any] | None:
    start_pin = SNAPSHOT_BY_ID.get(start) or SNAPSHOT_BY_NAME.get(_building_name(start))
    end_pin = SNAPSHOT_BY_ID.get(end) or SNAPSHOT_BY_NAME.get(_building_name(end))
    if not start_pin or not end_pin:
        return None
    for reported in building_route_data["reported_routes"]:
        if (reported["from_building_id"], reported["to_building_id"]) != (start_pin["id"], end_pin["id"]):
            continue
        geometry = reported["geometry"]
        coordinates = geometry.get("coordinates")
        paths = coordinates if geometry.get("type") == "MultiLineString" else [coordinates]
        if not paths or not all(_valid_line(path) for path in paths):
            continue
        target = end_pin["name"] if not destination else f"{end_pin['name']} {destination['floor']} {destination['name']}"
        return {
            "status": "reference", "source": reported["name"], "building_ids": [start, end], "edge_ids": [],
            "distance_m": None, "geometry": geometry, "paths": paths, "guidance": [],
            "destination": destination, "data_version": catalog["data_version"],
            "message": f"{start_pin['name']} → {target} · 항공뷰·공개 보행망 접근 참고",
            "reported_route": {
                **{key: reported[key] for key in (
                    "id", "status", "depart_access", "arrival_access", "geometry_method", "field_verified",
                    "step_free", "stages", "indoor_reference", "usage_report",
                )},
                "arrival_reference": reported.get("arrival_reference"),
                "sources": [building_route_data["sources"][key] for key in reported["source_refs"]],
            },
        }
    return None


def _route_with_campus_guide(
    start: str,
    end: str,
    *,
    facility_id: str | None = None,
    mode: str = "SHORTEST",
    start_floor: str | None = None,
    end_floor: str | None = None,
    strict_errors: bool = False,
    prefer_reported: bool = True,
) -> dict[str, Any]:
    floor_options = {"start_floor": _extract_floor(start_floor or ""), "end_floor": _extract_floor(end_floor or "")}
    route = _compute_route(
        start, end, facility_id=facility_id, mode=mode, strict_errors=strict_errors, **floor_options,
    )
    if route["status"] in {"unknown", "invalid_mode"}:
        return route
    alternatives = list(route.get("alternatives", ()))
    route = {key: value for key, value in route.items() if key != "alternatives"}
    if prefer_reported and mode in {"SHORTEST", "CAMPUS"}:
        reported = _reported_campus_route(start, end, route.get("destination"))
        if reported:
            alternatives.append(reported)
    endpoints = [_building_name(start), _building_name(end)]
    if not route.get("edge_ids") and mode == "SHORTEST" and facility_id is None and set(endpoints) == {"혜화관", "만해관"}:
        hyehwa_index = endpoints.index("혜화관")
        floors = (floor_options["start_floor"], floor_options["end_floor"])
        if floors[hyehwa_index] == "4층" and not floors[1 - hyehwa_index]:
            for idx, alternative in enumerate(alternatives):
                if alternative.get("source") == "정각교 교내 경로":
                    alternatives[idx], route = route, alternative
                    break

    primary = _enrich_route_with_campus_intel(route, start, end, mode=mode, **floor_options)
    if primary.get("source") == "교내 연결 통로" and route.get("source") != primary["source"] and route["status"] == "ok":
        alternatives.insert(0, route)
    primary["alternatives"] = [
        _enrich_route_with_campus_intel(alt, start, end, mode=mode, **floor_options, allow_indoor_switch=False)
        for alt in alternatives
    ]
    if primary["status"] != "same_building" and mode != "ACCESSIBLE":
        guide = primary["campus_guide"]
        for course in reference_courses(indoor_access_data, guide["start_name"], guide["end_name"]):
            paths = [item["path"] for item in course["evidence"] if _valid_line(item.get("path"))]
            if not paths and len(course["evidence"]) == 1 and (guide.get("indoor_shortcut") or {}).get("id") == course["evidence"][0]["id"]:
                continue
            note = " · 통로 개방과 건물 내 층 이동 확인 필요"
            if len(course["evidence"]) == 1 and paths:
                note = " · 저장된 통로 위치, 현재 개방 여부 확인 필요"
            primary["alternatives"].append({
                "status": "reference", "source": "교내 연결 동선 참고",
                "message": course["title"] + note,
                "distance_m": None, "paths": paths, "guidance": [], "geometry": _route_geometry(paths),
                "destination": primary.get("destination"), "course_evidence": course["evidence"],
                "campus_guide": {
                    **guide,
                    "steps": [
                        *course["steps"],
                        *(step for step in guide["steps"] if step["phase"] == "건물 연결 통로"),
                    ],
                },
            })
    if mode != "ACCESSIBLE" and primary["status"] == "route_unavailable":
        candidates = primary.pop("alternatives")
        partial = next((candidate for candidate in candidates if candidate["paths"]), None)
        if partial is not None:
            merged = {**partial, "alternatives": [candidate for candidate in candidates if candidate is not partial]}
            if primary.get("unified_route"):
                merged["unified_route"] = primary["unified_route"]
            if primary.get("unified_routes"):
                merged["unified_routes"] = primary["unified_routes"]
            return merged
        locations = primary["campus_guide"]["building_locations"]
        if osm_network and {"start", "end"} <= locations.keys() and start != end:
            origin, target = locations["start"], locations["end"]
            start_pin = SNAPSHOT_BY_ID.get(start) or SNAPSHOT_BY_NAME.get(origin["name"])
            end_pin = SNAPSHOT_BY_ID.get(end) or SNAPSHOT_BY_NAME.get(target["name"])
            if start_pin and end_pin:
                paths = osm_network.partial_paths(
                    start_pin["id"], end_pin["id"], (origin["lng"], origin["lat"]), (target["lng"], target["lat"]),
                )
                if paths:
                    primary.update(
                        status="reference", source="공개 보행망 일부 구간", paths=paths, geometry=_route_geometry(paths),
                        message=f"{origin['name']} → {target['name']} · 확인된 보행 구간만 표시했어요. 끊긴 구간은 현장 확인이 필요해요.",
                        attribution={"label": osm_data["attribution"], "url": osm_data["source_url"]},
                    )
        primary["alternatives"] = candidates
    return primary


def _unified_chat_text(unified: dict[str, Any] | None, start_id: str, end_id: str) -> str | None:
    """통합 보행 그래프 결과를 챗봇 말풍선용으로 간결하게 요약합니다."""
    if not unified or unified.get("status") != "continuous" or not unified.get("directions"):
        return None
    start_floor = unified.get("start_floor")
    end_floor = unified.get("end_floor")
    head = (
        f"{_building_name(start_id)}{' ' + start_floor if start_floor and start_floor != '야외' else ''} → "
        f"{_building_name(end_id)}{' ' + end_floor if end_floor and end_floor != '야외' else ''} · "
        f"약 {unified['distance_m']}m · 도보 약 {unified['walk_minutes']}분"
    )
    highlights: list[str] = []
    for step in unified["directions"]:
        kind = step["kind"]
        if kind == "elevator":
            highlights.append("승강기 이동")
        elif kind in {"skybridge", "indoor_passage"}:
            short = step["text"].split(" · ")[0]
            highlights.append(short)
        elif kind == "outdoor_stairs":
            highlights.append("야외 계단")
        elif kind == "campus_road":
            highlights.append(f"교내 도로 {step['distance_m']}m")
    # 중복 제거하되 순서 유지
    highlights = list(dict.fromkeys(highlights))
    lines = [head]
    if highlights:
        lines.append("주요 구간 · " + " → ".join(highlights[:5]))
    if unified.get("caveats"):
        lines.append(f"참고 · 확인 필요 {len(unified['caveats'])}건 (아래 상세 카드 참고)")
    return "\n".join(lines)


def _execute_route_for_chat(state: ChatState) -> dict[str, Any]:
    assert state.current_building_id and state.destination_building_id
    mode = state.route_mode
    enriched_route = _route_with_campus_guide(
        state.current_building_id,
        state.destination_building_id,
        facility_id=state.facility_id,
        mode=mode,
        start_floor=state.start_floor,
        end_floor=state.end_floor,
    )
    fac_list = [dict(FACILITIES_BY_ID[state.facility_id])] if state.facility_id else []
    message = enriched_route["message"]
    unified_text = _unified_chat_text(
        enriched_route.get("unified_route"), state.current_building_id, state.destination_building_id,
    )
    if unified_text:
        message = unified_text
    answer = chat_response(
        message,
        state=state,
        intent="route_search",
        facilities=fac_list,
        campus_map_cards=[],
        route=enriched_route,
        start_id=state.current_building_id,
        mode=mode,
    )
    services = _destination_services(state.destination_building_id)
    if state.destination_building_id in _all_known_building_ids():
        answer["destination_services"] = {
            "building_id": state.destination_building_id,
            "title": f"{_building_name(state.destination_building_id)} 편의시설",
            "options": services,
            "question": f"{_building_name(state.destination_building_id)}에서 어떤 편의시설을 이용하고 싶으세요? 예: 프린트, 식당, 편의점",
        }
    return answer


def _sort_local_facilities(facilities: list[dict[str, Any]], start_floor: str | None) -> list[dict[str, Any]]:
    current = normalize_floor(start_floor)

    def level(floor: str) -> int | None:
        if floor.isdecimal():
            return int(floor)
        if floor.startswith("b") and floor[1:].isdecimal():
            return -int(floor[1:])
        return None

    def rank(facility: dict[str, Any]) -> tuple[bool, float, str]:
        floor = normalize_floor(facility["floor"])
        a, b = level(current), level(floor)
        delta = abs(a - b) if a is not None and b is not None else math.inf
        return (not current or current != floor, delta, facility["name"])

    return sorted(facilities, key=rank) if current else facilities


def _route_walk_metric(route: dict[str, Any]) -> tuple[float, int | None] | None:
    unified = route.get("unified_route")
    if unified and unified.get("status") == "continuous" and unified.get("distance_m") is not None:
        return float(unified["distance_m"]), unified.get("walk_minutes")
    if route.get("status") == "ok" and route.get("distance_m") is not None and route.get("mapped_access") is not False:
        dist = float(route["distance_m"])
        return dist, max(1, round(dist / 66.0))
    return None


def _rank_surrounding_facilities(
    term: str, origin_id: str, state: ChatState, *, limit: int = 5,
) -> list[tuple[float, int | None, dict[str, Any], dict[str, Any]]]:
    data = search(term)
    origin = _best_building_point(origin_id)
    candidates_by_distance: dict[str, tuple[float, dict[str, Any]]] = {}
    if origin:
        for facility in data["facilities"] or data["campus_map_cards"]:
            dest_id = facility.get("building_id") or facility["id"]
            if dest_id in candidates_by_distance or dest_id == origin_id:
                continue
            point = _best_building_point(dest_id)
            if point:
                distance = _distance_m(origin[0], origin[1], point[0], point[1])
                candidates_by_distance[dest_id] = (distance, facility)
    candidates = [
        facility for _, facility in sorted(candidates_by_distance.values(), key=lambda item: item[0])[:limit]
    ]
    if not candidates:
        return []

    def route_to(facility: dict[str, Any]) -> dict[str, Any]:
        dest_id = facility.get("building_id") or facility["id"]
        return _route_with_campus_guide(
            origin_id, dest_id, facility_id=facility["id"] if "building_id" in facility else None,
            start_floor=state.start_floor, mode=state.route_mode, prefer_reported=False,
        )

    with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as pool:
        choices = list(zip(candidates, pool.map(route_to, candidates), strict=True))

    ranked: list[tuple[float, int | None, int, dict[str, Any], dict[str, Any]]] = []
    for index, (facility, route) in enumerate(choices):
        metric = _route_walk_metric(route)
        if metric is None:
            continue
        dist, walk_min = metric
        enriched_facility = {
            **facility,
            "walk_distance_m": round(dist),
            "walk_minutes": walk_min,
        }
        ranked.append((dist, walk_min, index, enriched_facility, route))
    ranked.sort(key=lambda item: (item[0], item[2]))
    return [(dist, walk_min, fac, route) for dist, walk_min, _, fac, route in ranked]


def _handle_nearest(term: str, state: ChatState) -> dict[str, Any]:
    origin_id = state.current_building_id
    if not origin_id:
        state.pending_slot = "current_building_id"
        state.facility_query = term
        return chat_response(
            f"{term} 시설을 찾을게요. 지금 어느 건물, 몇 층에 계세요?",
            state=state, intent="nearest_facility",
            clarification={"slot": "current_building_id", "candidates": []},
        )

    nearby = _sort_local_facilities(search(term, building_id=origin_id)["facilities"], state.start_floor)
    if nearby:
        same_floor = state.start_floor and normalize_floor(state.start_floor) == normalize_floor(nearby[0]["floor"])
        origin_label = f"{_building_name(origin_id)} {state.start_floor}" if state.start_floor else _building_name(origin_id)
        surrounding = _rank_surrounding_facilities(term, origin_id, state, limit=3)
        nearby_alternatives = [fac for _, _, fac, _ in surrounding]
        if same_floor:
            detail = f"{origin_label}에 등록된 시설을 먼저 보여드려요."
        else:
            top = nearby[0]
            top_loc = _format_location(top)
            detail = f"{origin_label} 기준으로 같은 건물 내 {top_loc}이(가) 가장 가까워요."
            if nearby_alternatives:
                alt = nearby_alternatives[0]
                alt_loc = _format_location(alt) if "building_id" in alt else alt["name"]
                detail += f" 주변 건물 중에서는 {alt_loc}(약 {alt['walk_distance_m']}m · 도보 {alt['walk_minutes']}분)도 있어요."
        resp = chat_response(
            detail, state=state, facilities=nearby, start_id=origin_id,
        )
        if nearby_alternatives:
            resp["nearby_facilities"] = nearby_alternatives
        return resp

    ranked = _rank_surrounding_facilities(term, origin_id, state, limit=5)
    if ranked:
        distance, walk_min, facility, route = ranked[0]
        structured_list = [fac for _, _, fac, _ in ranked if "building_id" in fac]
        card_list = [fac for _, _, fac, _ in ranked if "building_id" not in fac]
        structured = "building_id" in facility
        place = _format_location(facility) if structured else facility["name"]
        origin_label = f"{_building_name(origin_id)} {state.start_floor}" if state.start_floor else _building_name(origin_id)
        min_text = f" · 도보 약 {walk_min}분" if walk_min else ""
        return chat_response(
            f"{origin_label} 기준 주변 {len(ranked)}곳 중 가장 가까운 곳은 {place} (약 {round(distance)}m{min_text})입니다.",
            state=state, intent="nearest_facility",
            facilities=structured_list if structured else [],
            campus_map_cards=[] if structured else card_list,
            route=route, start_id=origin_id,
        )

    data = search(term)
    found = bool(data["facilities"] or data["campus_map_cards"])
    return chat_response(
        "현재 건물에 등록된 시설이 없어 교내 다른 위치를 안내해요. 도보 거리는 확인 필요."
        if found else "등록된 교내 시설을 찾지 못했어요.",
        state=state, intent="nearest_facility", facilities=data["facilities"],
        campus_map_cards=data["campus_map_cards"], start_id=origin_id,
    )


@app.get("/campus/corridor-survey")
def campus_corridor_survey(building_id: str | None = None):
    if building_id is None:
        return corridor_survey
    row = campus_access_survey(building_id)
    return {**corridor_survey, "corridors": [
        corridor for corridor in corridor_survey["corridors"]
        if row["building_id"] in corridor["building_ids"]
    ]}


class SurveyPoint(BaseModel):
    id: UUID
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    memo: str = Field(min_length=1, max_length=500)
    path: list[tuple[float, float]] | None = Field(default=None, min_length=2, max_length=200)


def survey_points_db() -> sqlite3.Connection:
    connection = sqlite3.connect(DATA / "campus_survey_points.sqlite3")
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE IF NOT EXISTS survey_points (
            id TEXT NOT NULL UNIQUE,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            memo TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS survey_lines (
            point_id TEXT PRIMARY KEY,
            path TEXT NOT NULL
        )
    """)
    return connection


SURVEY_POINT_QUERY = """
    SELECT p.id, p.latitude, p.longitude, p.memo, l.path
    FROM survey_points p LEFT JOIN survey_lines l ON l.point_id = p.id
"""


def survey_point_record(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    path = record.pop("path")
    if path:
        record["path"] = json.loads(path)
    return record


def _load_user_survey_points() -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    json_path = DATA / "campus_user_paths.json"
    if json_path.exists():
        data = json.loads(json_path.read_text(encoding="utf-8"))
        for rec in data.get("records", []):
            merged[str(rec["id"])] = rec
    db_path = DATA / "campus_survey_points.sqlite3"
    if db_path.exists():
        with closing(survey_points_db()) as connection:
            for row in connection.execute(SURVEY_POINT_QUERY + " ORDER BY p.rowid"):
                rec = survey_point_record(row)
                merged[str(rec["id"])] = rec
    return list(merged.values())


def _reload_unified_graph() -> None:
    global unified_graph
    if not osm_data:
        return
    unified_graph = UnifiedCampusGraph(
        snapshot,
        osm_data,
        indoor_access_data,
        access_survey,
        pedestrian_bridges_data,
        user_survey_points=_load_user_survey_points(),
    )


_reload_unified_graph()


@app.get("/campus/survey-points")
def list_survey_points():
    with closing(survey_points_db()) as connection:
        return [survey_point_record(row) for row in connection.execute(SURVEY_POINT_QUERY + " ORDER BY p.rowid")]


@app.post("/campus/survey-points")
def save_survey_point(point: SurveyPoint):
    memo = point.memo.strip()
    if not memo:
        raise HTTPException(status_code=422, detail="지점 메모를 입력해 주세요.")
    if point.path is not None and (
        not _valid_line(point.path) or point.path[0] != (point.longitude, point.latitude)
    ):
        raise HTTPException(status_code=422, detail="통로의 시작점과 끝점을 지도에서 지정해 주세요.")
    with closing(survey_points_db()) as connection, connection:
        connection.execute("""
            INSERT INTO survey_points (id, latitude, longitude, memo) VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET memo = excluded.memo
        """, (str(point.id), point.latitude, point.longitude, memo))
        if point.path is not None:
            connection.execute("""
                INSERT INTO survey_lines (point_id, path)
                SELECT id, ? FROM survey_points
                WHERE id = ? AND longitude = ? AND latitude = ?
                ON CONFLICT(point_id) DO NOTHING
            """, (json.dumps(point.path), str(point.id), point.longitude, point.latitude))
        saved = connection.execute(
            SURVEY_POINT_QUERY + " WHERE p.id = ?", (str(point.id),),
        ).fetchone()
    _reload_unified_graph()
    return survey_point_record(saved)


@app.get("/campus/access-survey")
def campus_access_survey(building_id: str | None = None):
    if building_id is None:
        return access_survey
    row = access_by_building.get(building_id)
    if row is None and building_id in CATALOG_BUILDINGS:
        pin = SNAPSHOT_BY_NAME.get(CATALOG_BUILDINGS[building_id]["name"])
        if pin:
            row = access_by_building.get(pin["id"])
    if row is None:
        raise HTTPException(status_code=404, detail="등록된 장소를 찾지 못했습니다.")
    return row


@app.post("/campus/access-survey/record")
def record_entrance_survey(update: EntranceSurveyUpdate):
    """항공뷰·로드뷰 검증 후 확정된 출입문 좌표와 무계단 여부를 조사 JSON에 저장합니다."""
    row = campus_access_survey(update.building_id)
    row["observation_type"] = "entrance"
    row["entrance_label"] = update.entrance_label.strip()
    row["entrance_point"] = {
        "latitude": round(update.entrance_latitude, 7),
        "longitude": round(update.entrance_longitude, 7),
    }
    row["step_free"] = update.step_free
    if update.currently_open is not None:
        row["currently_open"] = update.currently_open
    if update.access_notes is not None and update.access_notes.strip():
        row["access_notes"] = update.access_notes.strip()
    row["usable_as_route_node"] = update.usable_as_route_node

    (DATA / "campus_access_survey.json").write_text(
        json.dumps(access_survey, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    intel = intel_by_id.get(row["building_id"])
    if intel and intel.get("roadview_survey"):
        rv = intel["roadview_survey"]
        rv["observation_type"] = row["observation_type"]
        rv["entrance_label"] = row["entrance_label"]
        rv["entrance_point"] = row["entrance_point"]
        rv["step_free"] = row["step_free"]
        rv["currently_open"] = row["currently_open"]
        rv["access_notes"] = row["access_notes"]
        rv["usable_as_route_node"] = row["usable_as_route_node"]
        (DATA / "campus_intelligence.json").write_text(
            json.dumps(campus_intel, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return {"status": "saved", "record": row}


def _resolve_all_buildings(phrase: str) -> list[dict[str, Any]]:
    """문장 안에 언급된 모든 고유 건물(별칭 포함)을 긴 이름 우선으로 찾습니다."""
    found: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    remaining = phrase
    for _, _, norm_name, summary in BUILDING_ENTRIES:
        if norm_name in remaining and summary["name"] not in seen_names:
            seen_names.add(summary["name"])
            found.append(summary)
            remaining = remaining.replace(norm_name, " ")
    return found


def entrance_answer(phrase: str) -> str:
    building = resolve_building(phrase)
    if not building:
        return "어느 건물의 출입구를 찾으세요? 예를 들어 ‘혜화별관 출입구’라고 물어보세요."
    try:
        row = campus_access_survey(building["id"])
    except HTTPException:
        return f"{building['name']}의 출입구 조사 자료가 아직 등록되지 않았습니다."
    messages = [row["name"]]
    kinds = {"entrance": "영상에서 보이는 출입문", "candidate": "출입문 후보"}
    if row["entrance_label"] and row["observation_type"] in kinds:
        messages.append(f"{kinds[row['observation_type']]} · {row['entrance_label']}")
    messages.extend([row["approach_observation"], row["access_notes"]])
    messages.append(f"로드뷰 표시 촬영월 · {row['capture_month_as_displayed']}")
    nearby = campus_corridor_survey(row["building_id"])["corridors"]
    if nearby:
        messages.append("항공뷰와 거리뷰를 대조한 주변 구간 · " + " / ".join(c["name"] for c in nearby))
    for walk in indoor_access_data.get("documented_walks", []):
        if walk["from"]["building_id"] == row["building_id"]:
            messages.append(f"학교 동선 안내 · {walk['text']}")
    return "\n".join(messages)


@app.get("/campus/intelligence")
def campus_intelligence(building_id: str | None = None):
    if building_id is None:
        return campus_intel
    row = intel_by_id.get(building_id)
    if row is None:
        raise HTTPException(status_code=404, detail="등록된 건물 인텔리전스 정보를 찾지 못했습니다.")
    return row


@app.get("/campus/indoor-access")
def indoor_access():
    return indoor_access_data


def indoor_answer(phrase: str) -> str:
    data = indoor_access()
    mentioned = _resolve_all_buildings(phrase)
    names = {building["name"] for building in mentioned}
    ids = {_canonical_building_id(building["id"]) for building in mentioned}
    ask_survey = any(term in phrase for term in ("조사후보", "확인후보", "현장조사"))
    only_elevators = (
        any(term in phrase for term in ("엘리베이터", "승강기", "에스컬레이터"))
        and not any(term in phrase for term in ("연결", "구름다리", "정각교"))
    )
    lines: list[str] = []
    if ask_survey:
        candidates = [
            area for area in data.get("survey_areas", [])
            if not ids or ids.intersection(_canonical_building_id(bid) for bid in area["building_ids"])
        ]
        if candidates:
            return "시설팀 문서에서 찾은 조사 후보예요. 보행 허용 여부와 접점은 현장 확인이 필요해요.\n" + "\n".join(
                "- " + area["label"] for area in candidates
            )
        return "해당 건물 주변에 등록된 조사 후보가 없어요."

    if "에스컬레이터" in phrase:
        for item in campus_intel.get("campus_wide_osint", []):
            if "에스컬레이터" in item["title"]:
                lines.append(f"[참고 OSINT] {item['title']} · {item['summary']}")

    if not only_elevators:
        for r in data["connections"]:
            endpoints = {r["from"], r["to"]}
            if names and (not names.intersection(endpoints) or (len(names) >= 2 and not endpoints.issubset(names))):
                continue
            origin = f"{r['from']} {r['from_floor'] or '(연결층 미확인)'}"
            target = f"{r['to']} {r['to_floor'] or '(연결층 미확인)'}"
            lines.append(f"{origin} ↔ {target} · {r['kind']}")
            if names:
                lines.extend(_connection_notes(r))
            elif r.get("access_note"):
                lines.append(r["access_note"])

        if len(names) >= 2:
            for walk in data.get("documented_walks", []):
                if {walk["from"]["name"], walk["to"]["name"]}.issubset(names):
                    lines.append(f"{_walk_title(walk)} · {walk['text']}")

    if only_elevators:
        for elevator in data["elevators"]:
            if not names or elevator["building"] in names:
                lines.append(_elevator_text(elevator))

    for b in mentioned:
        intel = intel_by_id.get(b["id"])
        for note in (intel or {}).get("osint_accessibility", []):
            if note["verification_status"] == "osint_reference":
                lines.append(f"[참고 OSINT · {intel['name']}] {note['note']}")

    if any(term in phrase for term in ("계단없이", "계단피", "무계단", "휠체어")):
        lines.insert(0, "캠퍼스 내부에서 계단 없이 이어지는 경로는 아직 현장 검증이 완료되지 않았습니다.")
    if not lines:
        target = ", ".join(sorted(names)) if names else "해당 건물"
        return f"{target}의 연결 통로나 엘리베이터 정보가 아직 등록되지 않았습니다."
    return "\n".join(lines)


def _split_location_context(phrase: str) -> tuple[str, str]:
    for separator in re.finditer(r"에있는데|에있고|에서|인데|부터|→|->", phrase):
        origin = phrase[:separator.start()]
        if resolve_building(origin):
            return origin, phrase[separator.end():]
    return "", phrase


def _building_only(phrase: str, building: dict[str, Any] | None) -> bool:
    if not building:
        return False
    text = re.sub(r"(?:지하|b)?[0-9]+층", "", phrase)
    text = re.sub(r"(?:까지|으로|에있어요|에있어|입니다|이야)[.!?]*$", "", text)
    text = re.sub(r"^지금|^현재", "", text).strip(".!?")
    return text in {normalize(name) for name in [building["name"], *building["aliases"]]}


def _facility_term(text: str, building: dict[str, Any] | None) -> str | None:
    names = {normalize(name) for name in [building["name"], *building["aliases"]]} if building else set()
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, "")
    matches = [
        term for term in SEARCH_TERMS
        if term and normalize(term) not in names and normalize(term) in text
    ]
    return min(matches, key=lambda term: (-len(normalize(term)), term), default=None)


def _nearest_building_from_coords(latitude: float, longitude: float, max_distance_m: float = 120.0) -> str | None:
    if not unified_graph:
        return None
    best: tuple[float, str] | None = None
    for bid, info in unified_graph.buildings.items():
        d = distance_m((longitude, latitude), info["point"])
        if d <= max_distance_m and (best is None or d < best[0]):
            best = (d, bid)
    return _canonical_building_id(best[1]) if best else None


def _building_floors(building_id: str) -> list[str]:
    if not unified_graph:
        return []
    pin = SNAPSHOT_BY_ID.get(building_id) or SNAPSHOT_BY_NAME.get(_building_name(building_id))
    bid = pin["id"] if pin else building_id
    info = unified_graph.buildings.get(bid)
    return list(info["floors"]) if info else []


def _begin_route(
    state: ChatState,
    destination_id: str,
    facility_id: str | None = None,
    *,
    prompt_floor_if_unknown: bool = False,
) -> dict[str, Any]:
    state.intent = "route_search"
    state.destination_building_id = _canonical_building_id(destination_id)
    state.facility_id = facility_id
    state.candidate_ids = []
    if state.current_building_id:
        if prompt_floor_if_unknown and not state.start_floor:
            floors = _building_floors(state.current_building_id)
            if len(floors) > 1:
                state.pending_slot = "start_floor"
                return chat_response(
                    f"현재 {_building_name(state.current_building_id)} 몇 층에 계신가요?",
                    state=state, intent="route_search",
                    clarification={
                        "slot": "start_floor",
                        "candidates": [{"id": fl, "label": fl} for fl in floors],
                    },
                    mode=state.route_mode,
                )
        state.pending_slot = None
        return _execute_route_for_chat(state)
    state.pending_slot = "current_building_id"
    place = _format_location(FACILITIES_BY_ID[facility_id]) if facility_id else _building_name(destination_id)
    return chat_response(
        f"{place}까지 안내할게요. 지금 어느 건물에 계세요?",
        state=state, intent="route_search",
        clarification={"slot": "current_building_id", "candidates": []}, mode=state.route_mode,
    )


def _ask_local(question: Question):
    phrase = normalize(question.query)
    state = _validate_state(question.state)

    if phrase in RESET_PHRASES:
        return chat_response(
            "대화를 처음부터 다시 시작할게요. 어떤 시설이나 경로를 찾으세요?",
            state=ChatState(),
        )

    gps_origin_used = False
    if question.latitude is not None and question.longitude is not None and not state.current_building_id:
        gps_bid = _nearest_building_from_coords(question.latitude, question.longitude)
        if gps_bid:
            state.current_building_id = gps_bid
            gps_origin_used = True

    if state.pending_slot == "start_floor" and state.current_building_id:
        picked_floor = _extract_floor(question.selected_id or "") or _extract_floor(phrase)
        if picked_floor:
            state.start_floor = picked_floor
            state.pending_slot = None
            if state.destination_building_id:
                return _execute_route_for_chat(state)

    ask_floor = question.prompt_floor_if_unknown or gps_origin_used

    if question.route_to_id:
        place_id = question.route_to_id
        facility = FACILITIES_BY_ID.get(place_id)
        new_state = ChatState(
            current_building_id=state.current_building_id, start_floor=state.start_floor,
            route_mode=state.route_mode,
        )
        if facility:
            return _begin_route(new_state, facility["building_id"], place_id)
        if place_id in _all_known_building_ids() or place_id in FACILITY_CARDS_BY_ID:
            return _begin_route(new_state, place_id)
        return chat_response("등록된 목적지를 확인하지 못했어요.", state=state)

    start_text, target_text = _split_location_context(phrase)
    start = resolve_building(start_text)
    target = resolve_building(target_text)
    start_floor = _extract_floor(start_text)
    target_floor = _extract_floor(target_text)
    target_is_building = _building_only(target_text, target)
    indoor_requested = bool((start or state.current_building_id) and target and any(
        word in target_text for word in INDOOR_ROUTE_TERMS
    ))
    explicit_info_only = any(word in phrase for word in ("몇층", "메뉴", "영업", "운영시간", "전화번호"))
    is_route = (
        any(word in phrase for word in ROUTE_KEYWORDS)
        or bool(start and target and not explicit_info_only)
        or indoor_requested
    )
    is_nearest = any(word in phrase for word in NEAREST_KEYWORDS)
    stair_free_asked = any(term in phrase for term in ("계단없이", "계단피", "무계단", "휠체어"))
    mode = "SHORTEST"
    if "편한" in phrase or "편안한" in phrase or stair_free_asked:
        mode = "ACCESSIBLE"
    elif any(word in phrase for word in CAMPUS_MODE_TERMS):
        mode = "CAMPUS"
        is_route = is_route or bool(start and target)

    if state.pending_slot == "place_candidate" and state.candidate_ids and not start:
        picked = _match_candidate_selection(question.query, question.selected_id, state.candidate_ids)
        if picked:
            state.candidate_ids = []
            state.pending_slot = None
            facility = FACILITIES_BY_ID.get(picked)
            dest_id = facility["building_id"] if facility else _canonical_building_id(picked)
            if state.intent == "route_search":
                return _begin_route(state, dest_id, picked if facility else None)
            state.destination_building_id = dest_id
            state.facility_id = picked if facility else None
            if facility:
                return chat_response(
                    f"{facility['name']}은(는) {_format_location(facility)}에 있어요.",
                    state=state, intent="facility_lookup", facilities=[dict(facility)],
                )
            return chat_response(
                f"{_building_name(dest_id)}의 등록된 시설 안내입니다.", state=state,
                intent="facility_lookup", facilities=search("", building_id=dest_id)["facilities"],
            )

    correcting = phrase.startswith(CORRECTION_PREFIXES) and ("출발" in phrase or "에서" in phrase)
    waiting_for_origin = (
        state.pending_slot == "current_building_id"
        and not is_route and (target_is_building or (start and not target_text))
    )
    if waiting_for_origin or correcting:
        building = start or target
        if building:
            state.current_building_id = _canonical_building_id(building["id"])
            state.start_floor = start_floor if start else target_floor
            state.pending_slot = None
            if mode != "SHORTEST":
                state.route_mode = mode
            if state.destination_building_id:
                return _execute_route_for_chat(state)
            if state.intent == "nearest_facility" and state.facility_query:
                return _handle_nearest(state.facility_query, state)

    # "학식"은 상록원 별칭이기도 하지만 경로 안내 직후에는 서비스 요청으로 해석합니다.
    generic_meal_request = phrase.rstrip(".!?") in {"학식", "학식메뉴", "식당", "식단", "오늘메뉴", "오늘밥"}
    if not start and (not target or generic_meal_request) and not is_route and not is_nearest:
        service_reply = _destination_service_reply(question.query, state)
        if service_reply is not None:
            return service_reply

    if any(word in phrase for word in MENU_KEYWORDS) and not is_route:
        return _handle_menu_query(phrase, state)

    walk = _documented_walk_for_text(phrase)
    if walk:
        titles = " · ".join(source["title"] for source in walk["sources"])
        return chat_response(
            f"{walk['title']}\n{walk['text']}\n자료 · {titles}",
            state=state, intent="route_search",
        )

    if not is_route:
        if any(word in phrase for word in (
            "엘리베이터", "승강기", "에스컬레이터", "구름다리", "정각교", "연결통로", "연결된", "연결돼", "연결되",
            "계단없이", "계단피", "무계단", "휠체어", "조사후보", "확인후보", "현장조사",
        )):
            return chat_response(indoor_answer(phrase), state=state, intent="facility_lookup")
        if any(word in phrase for word in ("출입구", "출입문", "입구")) and not is_nearest:
            return chat_response(entrance_answer(phrase), state=state, intent="facility_lookup")

    origin_id = _canonical_building_id(start["id"]) if start else state.current_building_id
    if not start:
        start_floor = state.start_floor
    new_state = ChatState(current_building_id=origin_id, start_floor=start_floor, route_mode=mode)

    ambiguity = _detect_ambiguity(target_text)
    if ambiguity:
        building_id, facility_id = ambiguity
        new_state.intent = "route_search" if is_route else "facility_lookup"
        new_state.pending_slot = "place_candidate"
        new_state.candidate_ids = [building_id, facility_id]
        new_state.end_floor = target_floor if is_route else None
        fac = FACILITIES_BY_ID[facility_id]
        return chat_response(
            f"{_building_name(building_id)} 건물을 찾으시나요, {_format_location(fac)} {fac['name']}을(를) 찾으시나요?",
            state=new_state, clarification={
                "slot": "place_candidate", "candidates": _candidate_descriptors(new_state.candidate_ids),
            },
        )

    facility_text = target_text
    if is_route:
        for word in (*ROUTE_KEYWORDS, *CAMPUS_MODE_TERMS, *INDOOR_ROUTE_TERMS):
            facility_text = facility_text.replace(word, "")
    term = None if target_is_building else _facility_term(facility_text, target)
    target_id = _canonical_building_id(target["id"]) if target else None

    default_meal_id = building_route_data["default_meal_facility"].get(target_id)
    meal_requested = any(word in target_text for word in ("식당", "학식", "푸드코트", "밥먹", "식사"))
    facility_information = any(word in target_text for word in ("운영", "메뉴", "가격", "몇시"))
    if default_meal_id and meal_requested and (is_route or (origin_id and not facility_information)):
        is_route = True
        if not target_floor and (term is None or normalize(term) in {"식당", "교내식당", "상록원식당"}):
            return _begin_route(new_state, target_id, default_meal_id, prompt_floor_if_unknown=ask_floor)

    if is_route and target_id and (not term or target_is_building):
        new_state.end_floor = target_floor
        return _begin_route(new_state, target_id, prompt_floor_if_unknown=ask_floor)

    if is_route and target_id and term:
        facilities = search(term, building_id=target_id, floor=target_floor)["facilities"]
        if len(facilities) == 1:
            return _begin_route(new_state, target_id, facilities[0]["id"], prompt_floor_if_unknown=ask_floor)
        if facilities:
            new_state.intent = "route_search"
            new_state.pending_slot = "place_candidate"
            new_state.candidate_ids = [facility["id"] for facility in facilities]
            choose_message = (
                "안내받을 시설을 선택해 주세요." if len({facility["floor"] for facility in facilities}) == 1
                else "어느 층의 시설로 갈지 선택해 주세요."
            )
            return chat_response(
                choose_message, state=new_state,
                clarification={"slot": "place_candidate", "candidates": _candidate_descriptors(new_state.candidate_ids)},
            )
        return chat_response("목적지 건물에서 해당 시설을 찾지 못했어요.", state=new_state, intent="route_search")

    if term and (is_nearest or (origin_id and not target_id)):
        new_state.intent = "nearest_facility" if is_nearest or is_route else "facility_lookup"
        return _handle_nearest(term, new_state)

    if is_route:
        if term:
            facilities = search(term)["facilities"]
            if facilities:
                return chat_response(
                    "안내받을 시설의 길찾기를 눌러 주세요.", state=new_state, intent="route_search", facilities=facilities,
                )
        return chat_response("목적지 건물명이나 시설명을 알려 주세요.", state=new_state, intent="route_search")

    if is_nearest:
        return chat_response("찾으시는 시설 이름을 알려 주세요.", state=new_state, intent="nearest_facility")

    if start and not target_text:
        return chat_response(
            f"현재 위치를 {_building_name(origin_id)}{f' {start_floor}' if start_floor else ''}로 기억할게요. 무엇을 찾으세요?",
            state=new_state,
        )

    if target_is_building and target_id and ("에있어" in target_text or target_text.startswith(("지금", "현재"))):
        new_state.current_building_id = target_id
        new_state.start_floor = target_floor
        return chat_response(
            f"현재 위치를 {_building_name(target_id)}{f' {target_floor}' if target_floor else ''}로 기억할게요. 무엇을 찾으세요?",
            state=new_state,
        )

    if target_is_building and target_id and not target_floor:
        return _begin_route(new_state, target_id, prompt_floor_if_unknown=ask_floor)

    new_state.intent = "facility_lookup"
    new_state.destination_building_id = target_id
    if target_is_building and target_id:
        place = SNAPSHOT_BY_NAME.get(target["name"])
        cards = [{**place, "category": "캠퍼스 장소", "description": place["floor_info"]}] if place else []
        return chat_response(
            f"{_building_name(target_id)} 안내입니다.",
            state=new_state, campus_map_cards=cards, facilities=search("", building_id=target_id, floor=target_floor)["facilities"] if target_floor else [],
        )

    data = search(term or question.query.strip(), building_id=target_id, floor=target_floor)
    if target_id and term:
        building_names = {normalize(name) for name in [target["name"], *target["aliases"]]}
        data["campus_map_cards"] = [
            card for card in search(term)["campus_map_cards"]
            if any(name in normalize(card["name"] + (card["description"] or "")) for name in building_names)
        ]
    found = bool(data["facilities"] or data["campus_map_cards"])
    if len(data["facilities"]) == 1:
        new_state.facility_id = data["facilities"][0]["id"]
    return chat_response(
        "시설 안내를 찾았습니다." if found else "등록된 시설을 찾지 못했어요.",
        state=new_state, facilities=data["facilities"], campus_map_cards=data["campus_map_cards"],
    )


def _ai_route_candidate(route: dict[str, Any], route_id: str) -> dict[str, Any]:
    guide = route.get("campus_guide", {})
    evidence = route.get("course_evidence", [])
    reported = route.get("reported_route")
    if not evidence and reported:
        evidence = [{
            "id": reported["id"], "title": "항공뷰에 표시된 남쪽 교내 동선 제보",
            "kind": "제보", "notes": [
                reported["usage_report"], reported["geometry_method"], "실제 출입문·연결층은 미확인",
            ],
            "sources": reported["sources"],
        }]
    elif not evidence and guide.get("using_indoor") and guide.get("indoor_shortcut"):
        shortcut = guide["indoor_shortcut"]
        indoor = guide["indoor_option"]
        evidence = [{
            "id": shortcut.get("id", "indoor_route"), "title": indoor["label"], "kind": "학교 연결 통로",
            "notes": indoor["directions"], "sources": indoor.get("sources", []),
        }]
    if not evidence:
        source = route.get("source", "등록 경로")
        evidence = [{
            "id": f"{route_id}-map", "title": source,
            "kind": "공개 보행망" if route.get("attribution") else "보행 경로 조회",
            "notes": route.get("guidance", [])[:6],
            "sources": [route["attribution"]] if route.get("attribution") else [],
        }]
    offsets = guide.get("access_offsets_m", {})
    known_steps = any("계단" in item for item in route.get("guidance", []))
    indoor_shortcut = guide.get("indoor_shortcut") or {}
    return {
        "id": route_id, "source": route.get("source"), "summary": route["message"],
        "has_map_line": bool(route.get("paths")),
        "distance_m": route.get("distance_m"), "mapped_access": route.get("mapped_access"),
        "access_offsets_m": offsets,
        "step_free": True if (guide.get("using_indoor") and indoor_shortcut.get("step_free") is True)
        else False if known_steps else None,
        "has_indoor_connections": bool(route.get("course_evidence") or guide.get("using_indoor")),
        "steps": guide.get("steps", [])[:8],
        "evidence": evidence,
    }


def _add_ai_route_recommendation(question: str, response: dict[str, Any]) -> None:
    selected = response.get("route")
    if not selected or selected["status"] in {"same_building", "unknown", "invalid_mode"}:
        return
    guide = selected.get("campus_guide", {})
    start, end = guide.get("start_name"), guide.get("end_name")
    if not start or not end:
        return

    routes = [{key: value for key, value in selected.items() if key != "alternatives"}, *selected["alternatives"]]

    candidates = {
        f"route-{i}": option for i, option in enumerate(routes, 1)
        if option["status"] in {"ok", "reference"}
    }
    if not candidates:
        return
    evidence = [_ai_route_candidate(option, key) for key, option in candidates.items()]
    context = {
        "start": start, "start_floor": guide.get("start_floor"), "destination": end,
        "destination_floor": guide.get("end_floor"), "facility": selected.get("destination"),
        "mode": response["mode"],
    }
    recommendation = route_advisor.recommend_route(question, context, evidence)
    if not recommendation:
        selected["ai_recommendation"] = {"status": "unavailable"}
        selected["alternatives"] = [route for route in routes[1:] if route["status"] in {"ok", "reference"}]
        return

    route_id = recommendation["route_id"]
    chosen = candidates.get(route_id)
    chosen_evidence = next((row["evidence"] for row in evidence if row["id"] == route_id), [])
    if chosen:
        response["route"] = {
            **chosen, "alternatives": [option for option in candidates.values() if option is not chosen],
        }
        response["message"] = chosen["message"]
    else:
        response["route"] = {
            **routes[0], "alternatives": [option for option in candidates.values() if option is not routes[0]],
        }
        response["message"] = "요청한 조건에 맞는 경로는 등록된 근거로 확인하기 어려워요."
    response["route"]["ai_recommendation"] = {
        "status": "used", "chosen": bool(chosen), "reason": recommendation["reason"],
        "preference": recommendation["preference"],
        "evidence": [item for item in chosen_evidence if item["id"] in recommendation["evidence_ids"]],
    }


@app.post("/chat/ask")
def ask(question: Question):
    answer = _ask_local(question)
    if not route_advisor.configured():
        return answer

    phrase = normalize(question.query)
    previous = _validate_state(question.state)
    mentioned = _resolve_all_buildings(phrase)
    explicit_lookup = any(token in phrase for token in ("몇층", "영업", "운영시간", "메뉴", "전화번호", "출입구", "연결통로전체"))
    followup_mode = None
    if not answer.get("route") and not mentioned and previous.intent == "route_search" and not explicit_lookup:
        if any(token in phrase for token in ("계단없이", "계단피", "무계단", "휠체어")):
            followup_mode = "ACCESSIBLE"
        elif any(token in phrase for token in (
            "실내", "비안맞", "비피", "빗길", "엘리베이터로", "승강기로", "더짧", "교내길", "보통가는", "사람들이가는",
        )):
            followup_mode = "SHORTEST"
        if followup_mode and previous.current_building_id and previous.destination_building_id:
            previous.route_mode = followup_mode
            answer = _begin_route(previous, previous.destination_building_id, previous.facility_id)

    should_interpret = (
        not answer.get("route") and not answer.get("clarification")
        and not question.selected_id and not question.route_to_id
        and phrase not in RESET_PHRASES and not explicit_lookup
        and (len(mentioned) >= 2 or (mentioned and previous.current_building_id and answer["intent"] == "route_search"))
    )
    if should_interpret:
        relevant_ids = {_canonical_building_id(place["id"]) for place in mentioned}
        relevant_ids.add(previous.current_building_id)
        places = [
            {"id": place["id"], "name": place["name"], "aliases": (intel_by_id.get(place["id"]) or {}).get("aliases", [])}
            for place in snapshot["buildings"] if _canonical_building_id(place["id"]) in relevant_ids
        ]
        previous_id = next(
            (place["id"] for place in places if _canonical_building_id(place["id"]) == previous.current_building_id), None,
        )
        interpretation = route_advisor.interpret_route(question.query, places, previous_id)
        if interpretation:
            start_id = interpretation["start_id"] or previous.current_building_id
            route_mode = interpretation["mode"]
            if any(token in phrase for token in ("계단없이", "계단피", "무계단", "휠체어")):
                route_mode = "ACCESSIBLE"
            route_state = ChatState(
                current_building_id=_canonical_building_id(start_id) if start_id else None,
                start_floor=_extract_floor(interpretation["start_floor"] or "") if interpretation["start_id"] else previous.start_floor,
                end_floor=_extract_floor(interpretation["end_floor"] or ""), route_mode=route_mode,
            )
            answer = _begin_route(route_state, interpretation["end_id"])

    _add_ai_route_recommendation(question.query, answer)
    return answer


def _compute_route(
    start: str,
    end: str,
    *,
    facility_id: str | None = None,
    mode: str = "SHORTEST",
    strict_errors: bool = False,
    start_floor: str | None = None,
    end_floor: str | None = None,
) -> dict[str, Any]:
    if mode not in VALID_ROUTE_MODES:
        if strict_errors:
            raise HTTPException(status_code=422, detail="지원하지 않는 경로 옵션입니다.")
        return {
            "status": "invalid_mode",
            "building_ids": [],
            "edge_ids": [],
            "distance_m": None,
            "geometry": None,
            "paths": [],
            "guidance": [],
            "destination": None,
            "data_version": catalog["data_version"],
            "message": "지원하지 않는 경로 옵션입니다.",
        }

    known_pins = {p["id"]: p for p in snapshot["buildings"]}
    known_pins.update({p["id"]: p for p in snapshot["facilities"]})
    known_pins.update({b["id"]: SNAPSHOT_BY_NAME.get(b["name"]) for b in catalog["buildings"]})

    if start not in known_pins or end not in known_pins:
        if strict_errors:
            raise HTTPException(status_code=404, detail="존재하지 않는 건물 또는 장소 ID입니다.")
        return {
            "status": "unknown",
            "building_ids": [],
            "edge_ids": [],
            "distance_m": None,
            "geometry": None,
            "paths": [],
            "guidance": [],
            "destination": None,
            "data_version": catalog["data_version"],
            "message": "출발지와 목적지 좌표를 확인해 주세요.",
        }

    start_canon = _canonical_building_id(start)
    end_canon = _canonical_building_id(end)

    destination_info = None
    if facility_id is not None:
        fac = FACILITIES_BY_ID.get(facility_id)
        if not fac:
            if strict_errors:
                raise HTTPException(status_code=404, detail="존재하지 않는 시설 ID입니다.")
        elif fac["building_id"] != end_canon:
            if strict_errors:
                raise HTTPException(
                    status_code=422,
                    detail="지정한 시설이 도착 건물에 속하지 않습니다.",
                )
        else:
            destination_info = _facility_summary(fac)

    if destination_info and not end_floor:
        end_floor = _extract_floor(destination_info["floor"] or "")
    campus_result = _campus_route(
        start_canon, end_canon, destination_info, start_floor=start_floor, end_floor=end_floor,
        step_free=mode == "ACCESSIBLE",
    )
    if start_canon == end_canon:
        if campus_result:
            return campus_result
        suffix = (
            f" {destination_info['name']}은(는) {destination_info['floor'] or '옥외'}에 있어요."
            if destination_info
            else ""
        )
        return {
            "status": "same_building",
            "building_ids": [start_canon],
            "edge_ids": [],
            "distance_m": None,
            "geometry": None,
            "paths": [],
            "guidance": [],
            "destination": destination_info,
            "data_version": catalog["data_version"],
            "message": f"출발지와 목적지가 같은 건물({_building_name(start_canon)})입니다.{suffix}",
        }

    unified_info = None
    unified_routes: list[dict[str, Any]] = []
    route_floor_guide = None
    if unified_graph:
        start_pin = SNAPSHOT_BY_ID.get(start_canon) or SNAPSHOT_BY_NAME.get(_building_name(start_canon))
        end_pin = SNAPSHOT_BY_ID.get(end_canon) or SNAPSHOT_BY_NAME.get(_building_name(end_canon))
        if start_pin and end_pin:
            route_floor_guide = classic_floor_guide(start_pin["id"], end_pin["id"])
            unified_routes = unified_graph.find_routes(
                start_pin["id"],
                end_pin["id"],
                start_floor=start_floor,
                end_floor=end_floor,
                step_free=mode == "ACCESSIBLE",
                include_documented_indoor=True,
                allow_road_fallback=True,
                max_routes=4,
            )
            shortcut_candidate = _shortcut_to_unified_route(start_pin, end_pin)
            if shortcut_candidate and (mode != "ACCESSIBLE" or shortcut_candidate["step_free"]):
                unified_routes.append(shortcut_candidate)
            if unified_routes:
                unified_routes = _rank_unified_routes(start_canon, end_canon, unified_routes)
                unified_info = unified_routes[0]
            else:
                unified_info = unified_graph.find_route(
                    start_pin["id"],
                    end_pin["id"],
                    start_floor=start_floor,
                    end_floor=end_floor,
                    step_free=mode == "ACCESSIBLE",
                    include_documented_indoor=True,
                    allow_road_fallback=True,
                )

    candidates = []
    if mode != "ACCESSIBLE":
        candidates = [
            route for route in (
                _campus_route(start_canon, end_canon, destination_info),
                _osm_campus_route(start_canon, end_canon, destination_info),
            ) if route
        ]
    if candidates:
        result = {**candidates[0], "alternatives": candidates[1:]}
        if unified_info:
            result["unified_route"] = unified_info
        if unified_routes:
            result["unified_routes"] = unified_routes
        if route_floor_guide:
            result["floor_guide"] = route_floor_guide
        return result

    message = (
        "출입구부터 도착지까지 확인된 무계단 경로가 아직 없어요."
        if mode == "ACCESSIBLE"
        else f"{_building_name(start_canon)}에서 {_building_name(end_canon)}까지 이어지는 인도·계단·교내 통로를 아직 확보하지 못했어요."
    )
    result = {
        "status": "route_unavailable", "building_ids": [start_canon, end_canon],
        "edge_ids": [], "distance_m": None, "geometry": None, "paths": [],
        "guidance": [], "destination": destination_info, "data_version": catalog["data_version"],
        "message": message,
    }
    if unified_info:
        result["unified_route"] = unified_info
    if unified_routes:
        result["unified_routes"] = unified_routes
    if route_floor_guide:
        result["floor_guide"] = route_floor_guide
    return result


@app.get("/campus/coverage")
def campus_coverage(include_documented_indoor: bool = False):
    if not unified_graph:
        raise HTTPException(status_code=503, detail="보행망 데이터가 로드되지 않았습니다.")
    return unified_graph.audit_coverage(include_documented_indoor=include_documented_indoor)


def _osm_campus_route(start: str, end: str, destination: dict[str, Any] | None) -> dict[str, Any] | None:
    if not osm_network or not osm_data:
        return None
    start_pin = SNAPSHOT_BY_ID.get(start) or SNAPSHOT_BY_NAME.get(_building_name(start))
    end_pin = SNAPSHOT_BY_ID.get(end) or SNAPSHOT_BY_NAME.get(_building_name(end))
    if not start_pin or not end_pin or start_pin["id"] == end_pin["id"]:
        return None
    a, b = _best_building_point(start), _best_building_point(end)
    if not a or not b:
        return None
    walk = osm_network.route(start_pin["id"], end_pin["id"], (a[1], a[0]), (b[1], b[0]))
    if not walk:
        return None

    path = walk["path"]
    distance = walk["distance_m"]
    connection = _find_indoor_shortcut(start_pin["name"], end_pin["name"])
    mapped_ways = set((connection or {}).get("mapped_path", {}).get("way_ids", []))
    bridge = bool(mapped_ways and mapped_ways.issubset(walk["way_ids"]))
    source = f"{connection['kind']} 교내 경로" if bridge else "교내 보행로"
    detail = "연결 통로까지 실제 층 이동과 개방 여부 확인 필요." if bridge else "야외 보행선 기준."
    if not walk["mapped_access"]:
        detail = "건물 인근 보행로 사이 거리예요. 일부 건물의 출입구 연결은 현장 확인이 필요해요."

    return {
        "status": "ok", "source": source, "building_ids": [start, end], "edge_ids": [],
        "distance_m": distance, "paths": [path], "geometry": _route_geometry([path]),
        "osm_way_ids": walk["way_ids"], "mapped_access": walk["mapped_access"],
        "start_access": walk["start_access"], "end_access": walk["end_access"],
        "guidance": ["지도에 계단으로 등록된 구간을 지나요."] if walk["has_steps"] else [],
        "attribution": {"label": osm_data["attribution"], "url": osm_data["source_url"]},
        "destination": destination, "data_version": catalog["data_version"],
        "message": f"{_building_name(start)} → {_building_name(end)} · {source} 약 {distance:g}m. {detail}",
    }


def _campus_route(
    start: str,
    end: str,
    destination: dict[str, Any] | None,
    *,
    start_floor: str | None = None,
    end_floor: str | None = None,
    step_free: bool = False,
) -> dict[str, Any] | None:
    edges = {}
    for edge in campus_graph["edges"]:
        geometry = edge.get("geometry") or {}
        points = geometry.get("coordinates")
        if edge.get("currently_open") is False or edge.get("access") == "restricted":
            continue
        if step_free and (edge.get("step_free") is not True or not edge.get("from_floor") or not edge.get("to_floor")):
            continue
        if geometry.get("type") == "LineString" and _valid_line(points):
            edges[edge["id"]] = edge

    transitions = []
    for transition in campus_graph["verified_transitions"]:
        incoming = edges.get(transition["incoming_edge_id"])
        outgoing = edges.get(transition["outgoing_edge_id"])
        if not incoming or not outgoing:
            continue
        arrival = incoming["geometry"]["coordinates"][-1 if transition["incoming_direction"] == "forward" else 0]
        departure = outgoing["geometry"]["coordinates"][0 if transition["outgoing_direction"] == "forward" else -1]
        if _same_route_point(arrival, departure):
            transitions.append(transition)

    arrivals = {}
    departures = {}
    for edge_id, edge in edges.items():
        coordinates = edge["geometry"]["coordinates"]
        directions = [("forward", "from", "to", coordinates)]
        if edge.get("bidirectional") is True:
            directions.append(("reverse", "to", "from", coordinates[::-1]))
        for direction, origin, target, points in directions:
            for endpoints, role, point in ((departures, origin, points[0]), (arrivals, target, points[-1])):
                junction = edge.get(role + "_junction")
                floor = edge.get(role + "_floor")
                if junction and floor:
                    endpoints.setdefault((edge[role], floor, junction), []).append((edge_id, direction, point))

    for key, incoming_legs in arrivals.items():
        for incoming_id, incoming_direction, arrival in incoming_legs:
            for outgoing_id, outgoing_direction, departure in departures.get(key, ()):
                if incoming_id != outgoing_id and _same_route_point(arrival, departure):
                    transitions.append({
                        "incoming_edge_id": incoming_id, "incoming_direction": incoming_direction,
                        "via_building_id": key[0],
                        "outgoing_edge_id": outgoing_id, "outgoing_direction": outgoing_direction,
                    })

    result = find_shortest_route(
        {**campus_graph, "edges": list(edges.values()), "verified_transitions": transitions},
        start, end, start_floor=start_floor, end_floor=end_floor,
    )
    if not result or result["status"] != "ok":
        return None

    sections = []
    guidance = []
    for edge_id, direction in zip(result["edge_ids"], result["directions"], strict=True):
        edge = edges[edge_id]
        points = edge["geometry"]["coordinates"]
        sections.append(points if direction == "forward" else points[::-1])
        if edge.get("label"):
            first, last = ("from", "to") if direction == "forward" else ("to", "from")
            origin = " ".join(filter(None, (_building_name(edge[first]), edge.get(first + "_floor"))))
            target = " ".join(filter(None, (_building_name(edge[last]), edge.get(last + "_floor"))))
            guidance.append(f"{origin} → {target} · {edge['label']}")

    paths = _join_route_paths(sections)
    if len(paths) != 1:
        return None
    sequence = " → ".join(_building_name(v) for v in result["vertices"])
    source = "검증된 캠퍼스 보행 경로"
    distance = result["distance_m"]
    return {
        "status": "ok", "source": source, "building_ids": result["vertices"],
        "edge_ids": result["edge_ids"], "distance_m": distance, "paths": paths,
        "geometry": _route_geometry(paths), "guidance": guidance, "destination": destination,
        "data_version": catalog["data_version"], "message": f"{sequence} · {source} {distance:g}m",
    }


@app.get("/route/preview")
def route_preview(start: str, end: str, shape: str = "straight"):
    if shape not in {"straight", "curve"}:
        raise HTTPException(status_code=422, detail="지원하지 않는 연결선 형식입니다.")
    pins = {pin["id"]: pin for pin in snapshot["buildings"]}
    pins.update({b["id"]: SNAPSHOT_BY_NAME.get(b["name"]) for b in catalog["buildings"]})
    origin, destination = pins.get(start), pins.get(end)
    if not origin or not destination:
        raise HTTPException(status_code=404, detail="학교 지도에서 출발 또는 도착 건물을 찾지 못했습니다.")
    if origin["id"] == destination["id"]:
        return {"status": "same_building", "message": "출발지와 목적지가 같은 건물입니다.", "paths": []}
    try:
        x1, y1 = float(origin["longitude"]), float(origin["latitude"])
        x2, y2 = float(destination["longitude"]), float(destination["latitude"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="건물 좌표를 확인할 수 없습니다.") from None

    points = [[x1, y1], [x2, y2]]
    if shape == "curve":
        # A small perpendicular offset makes the two endpoints clear without implying road geometry.
        dx, dy = x2 - x1, y2 - y1
        cx, cy = (x1 + x2) / 2 - dy * 0.2, (y1 + y2) / 2 + dx * 0.2
        points = []
        for i in range(25):
            t = i / 24
            u = 1 - t
            points.append([u * u * x1 + 2 * u * t * cx + t * t * x2, u * u * y1 + 2 * u * t * cy + t * t * y2])

    label = "직선" if shape == "straight" else "곡선"
    return {
        "status": "reference_line",
        "paths": [points],
        "message": f"{origin['name']} → {destination['name']} · {label} 참고선. 실제 통행로는 확인되지 않았습니다.",
    }

def _handle_menu_query(phrase: str, state: ChatState) -> dict[str, Any]:
    targets: list[tuple[str, str]] = []
    if "기숙사" in phrase or "남산학사" in phrase:
        targets = [("F3", "남산학사 기숙사식당")]
    elif "dflex" in phrase or "디플렉스" in phrase or "경영관" in phrase or "웰스토리" in phrase:
        targets = [("F242", "경영관 D-Flex")]
    elif "1층" in phrase or "솥앤누들" in phrase:
        targets = [("F90", "상록원 1층 식당(솥앤누들)")]
    elif "2층" in phrase:
        targets = [("F89", "상록원 2층 식당")]
    elif "3층" in phrase:
        targets = [("F2", "상록원 3층 식당")]
    else:
        targets = [
            ("F90", "상록원 1층 식당"),
            ("F89", "상록원 2층 식당"),
            ("F2", "상록원 3층 식당"),
            ("F3", "남산학사 기숙사식당"),
            ("F242", "경영관 D-Flex"),
        ]

    menu_items: list[dict[str, Any]] = []
    summaries: list[str] = []
    for card_id, fallback_name in targets:
        try:
            info = menus.menu_for_card(card_id)
        except (OSError, ValueError):
            info = None
        if not info:
            continue
        item = {"card_id": card_id, "name": info.get("restaurant") or fallback_name, **info}
        if item.get("image_url") and item["image_url"].startswith("/menus/"):
            item["image_url"] = "/classic" + item["image_url"]
        menu_items.append(item)
        if info.get("kind") == "text":
            today_meals = info.get("today_meals") or []
            if today_meals:
                corners = ", ".join(
                    f"{m.get('corner', '')}: {' / '.join(m.get('items', [])[:2])}".strip(": ")
                    for m in today_meals[:2]
                )
                summaries.append(f"{item['name']}({corners})")
            else:
                summaries.append(f"{item['name']}(오늘 등록 식단 없음)")
        else:
            summaries.append(f"{item['name']}({info.get('period', '주간 식단표 이미지')})")

    if menu_items:
        msg = "오늘의 교내 식단 안내입니다. " + " · ".join(summaries[:3])
    else:
        msg = "학교 식단 서버에 연결하지 못했습니다. 상단 '사진·영상 길찾기와 식단' 메뉴에서 다시 확인해 주세요."
    resp = chat_response(msg, state=state, intent="facility_lookup")
    resp["menus"] = menu_items
    return resp


def _shortcut_to_unified_route(start_pin: dict[str, Any], end_pin: dict[str, Any]) -> dict[str, Any] | None:
    if not (start_pin.get("latitude") and start_pin.get("longitude") and end_pin.get("latitude") and end_pin.get("longitude")):
        return None
    try:
        sc = shortcuts.router().route(start_pin, end_pin)
    except (OSError, ValueError, KeyError):
        return None
    if not sc or not sc.get("steps"):
        return None
    if any(
        "학술문화관 3층과 사회과학관 2층" in (step.get("text") or "")
        or "문화관 3층" in (step.get("from") or "") and "사회과학관 2층" in (step.get("to") or "")
        for step in sc["steps"]
    ):
        return None

    kind_map = {
        "outdoor": "walk",
        "walk": "walk",
        "elevator": "elevator",
        "stairs": "stairs",
        "bridge": "skybridge",
        "indoor": "indoor_passage",
    }
    directions = []
    segments = []
    floor_transitions = []
    for step in sc["steps"]:
        skind = kind_map.get(step.get("kind", "walk"), "walk")
        coords = [step["from_point"], step["to_point"]]
        directions.append({
            "kind": skind,
            "text": step["text"],
            "distance_m": step.get("meters", 0),
            "coordinates": coords,
            "verified": True,
        })
        from_fl = str(step.get("from_floor") or "야외")
        to_fl = str(step.get("to_floor") or "야외")
        segments.append({
            "type": skind,
            "floor": "야외" if skind == "walk" else from_fl,
            "from_floor": from_fl,
            "to_floor": to_fl,
            "distance_m": float(step.get("meters", 0)),
            "coordinates": coords,
            "verification": "verified",
            "is_road_fallback": False,
            "label": step["text"],
        })
        if skind in {"elevator", "stairs", "skybridge", "indoor_passage"}:
            floor_transitions.append({
                "point": step["from_point"],
                "type": skind,
                "from_floor": from_fl,
                "to_floor": to_fl,
                "label": step["text"],
            })

    has_stairs = any(s["kind"] == "stairs" for s in directions)
    return {
        "status": "continuous",
        "route_key": f"shortcut-{start_pin['id']}-{end_pin['id']}",
        "label": "영상 지름길 경로",
        "tags": ["지름길", "오르막회피"] + ([] if has_stairs else ["무계단"]),
        "step_free": not has_stairs,
        "has_stairs": has_stairs,
        "has_indoor_link": any(s["kind"] in {"skybridge", "indoor_passage"} for s in directions),
        "confidence": "verified",
        "distance_m": sc["distance_m"],
        "walk_minutes": sc["minutes"],
        "used_road_fallback": False,
        "road_fallback_m": 0,
        "start_floor": directions[0]["coordinates"] and (sc["steps"][0].get("from_floor") or None),
        "end_floor": sc["steps"][-1].get("to_floor") or None,
        "directions": directions,
        "caveats": [sc["note"]] if sc.get("note") else [],
        "segments": segments,
        "floor_transitions": floor_transitions,
        "partial_paths": [],
        "disconnected_reasons": [],
        "shortcut_sources": sc.get("sources", []),
    }


ROUTE_SELECTIONS_DB_PATH = DATA / "route_selections.sqlite3"
DEMO_STAGE = "normal"
DEMO_STAGE_META: dict[str, dict[str, Any]] = {
    "normal": {
        "stage": "normal",
        "label": "일반 모드",
        "description": "실제 저장된 사용자 보행로와 실시간 선택 횟수를 사용합니다.",
    },
    "initial": {
        "stage": "initial",
        "label": "1단계 · 서비스 초반",
        "description": "사용자 제보 보행로 0건 · 초기 공개 지도(OSM) 기본 경로만 제공합니다.",
    },
    "growing": {
        "stage": "growing",
        "label": "2단계 · 사용자 증가",
        "description": "학생들의 보행로 제보와 경로 선택 데이터가 쌓이기 시작한 상태입니다.",
    },
    "optimized": {
        "stage": "optimized",
        "label": "3단계 · 최적화 완료",
        "description": "직접 그린 교내 지름길·1층 보행로 전체 반영 + 다수 선택 경로 인기 추천 1위",
    },
}


class DemoStageRequest(BaseModel):
    stage: str = Field(pattern="^(normal|initial|growing|optimized)$")


def _load_all_user_paths() -> list[dict[str, Any]]:
    json_path = DATA / "campus_user_paths.json"
    merged: dict[str, dict[str, Any]] = {}
    if json_path.exists():
        for rec in json.loads(json_path.read_text(encoding="utf-8")).get("records", []):
            merged[rec["id"]] = rec
    for rec in list_survey_points():
        merged[rec["id"]] = rec
    return list(merged.values())


def _apply_demo_stage(stage: str) -> dict[str, Any]:
    global DEMO_STAGE, unified_graph
    DEMO_STAGE = stage
    all_paths = _load_all_user_paths()
    if stage == "initial":
        selected_paths: list[dict[str, Any]] = []
    elif stage == "growing":
        selected_paths = all_paths[: max(1, len(all_paths) // 2)]
    else:
        selected_paths = all_paths

    if osm_data:
        unified_graph = UnifiedCampusGraph(
            snapshot, osm_data, indoor_access_data, access_survey, pedestrian_bridges_data,
            user_survey_points=selected_paths or None,
        )
    return {
        **DEMO_STAGE_META[stage],
        "user_paths_count": len(selected_paths),
        "total_user_paths": len(all_paths),
    }


@app.get("/demo/stage")
def get_demo_stage():
    all_paths = _load_all_user_paths()
    count = (
        0 if DEMO_STAGE == "initial"
        else max(1, len(all_paths) // 2) if DEMO_STAGE == "growing"
        else len(all_paths)
    )
    return {
        **DEMO_STAGE_META.get(DEMO_STAGE, DEMO_STAGE_META["normal"]),
        "user_paths_count": count,
        "total_user_paths": len(all_paths),
    }


@app.post("/demo/stage")
def set_demo_stage(req: DemoStageRequest):
    return _apply_demo_stage(req.stage)


SIMULATION_PAIRS = [
    ("학술관", "1층", "사회과학관"),
    ("학술관", "1층", "경영관"),
    ("학술관", "2층", "혜화관"),
    ("혜화관", "1층", "만해관"),
    ("명진관", "1층", "신공학관"),
    ("명진관", "1층", "중앙도서관"),
    ("경영관", "1층", "상록원"),
]
_baseline_unified_graph: UnifiedCampusGraph | None = None


def _get_baseline_graph() -> UnifiedCampusGraph | None:
    global _baseline_unified_graph
    if _baseline_unified_graph is None and osm_data:
        _baseline_unified_graph = UnifiedCampusGraph(
            snapshot, osm_data, indoor_access_data, access_survey, pedestrian_bridges_data,
            user_survey_points=None,
        )
    return _baseline_unified_graph


def _extract_polyline(route: dict[str, Any]) -> list[list[float]]:
    coords: list[list[float]] = []
    for seg in route.get("segments", []):
        for pt in seg.get("coordinates", []):
            if not coords or coords[-1] != pt:
                coords.append(pt)
    return coords


@app.get("/simulation/campus-routes")
def simulation_campus_routes(start: str | None = None, end: str | None = None, start_floor: str | None = None):
    if not unified_graph:
        raise HTTPException(status_code=503, detail="보행망 데이터가 로드되지 않았습니다.")
    baseline = _get_baseline_graph() or unified_graph
    full_graph = unified_graph

    if start and end:
        s_pin = SNAPSHOT_BY_ID.get(start) or SNAPSHOT_BY_NAME.get(_building_name(start))
        e_pin = SNAPSHOT_BY_ID.get(end) or SNAPSHOT_BY_NAME.get(_building_name(end))
        pair_specs = (
            [(s_pin["name"], start_floor or "1층", e_pin["name"])]
            if s_pin and e_pin and s_pin["id"] != e_pin["id"]
            else SIMULATION_PAIRS
        )
    else:
        pair_specs = SIMULATION_PAIRS

    items: list[dict[str, Any]] = []
    for s_name, fl, e_name in pair_specs:
        sid = full_graph.name_to_id.get(s_name)
        eid = full_graph.name_to_id.get(e_name)
        if not sid or not eid:
            continue
        init_routes = baseline.find_routes(sid, eid, start_floor=fl, include_documented_indoor=True, max_routes=4)
        opt_routes = full_graph.find_routes(sid, eid, start_floor=fl, include_documented_indoor=True, max_routes=4)
        if not opt_routes:
            continue
        optimal = opt_routes[0]
        opt_poly = _extract_polyline(optimal)
        if len(opt_poly) < 2:
            continue

        # 초기/비최적 후보 경로들 (초기 그래프 우회 경로 + 현재 대안 경로 중 최적과 다른 것)
        initial_polys: list[list[list[float]]] = []
        seen_keys = {optimal.get("route_key")}
        initial_dist = optimal["distance_m"]
        initial_min = optimal["walk_minutes"]
        for cand in [*init_routes, *opt_routes[1:]]:
            key = cand.get("route_key")
            if key in seen_keys:
                continue
            poly = _extract_polyline(cand)
            if len(poly) >= 2:
                seen_keys.add(key)
                initial_polys.append(poly)
                if cand["distance_m"] > initial_dist:
                    initial_dist = cand["distance_m"]
                    initial_min = cand["walk_minutes"]

        items.append({
            "id": f"{sid}-{eid}",
            "title": f"{s_name} {fl} → {e_name}",
            "start_name": s_name,
            "end_name": e_name,
            "start_coord": list(full_graph.buildings[sid]["point"]),
            "end_coord": list(full_graph.buildings[eid]["point"]),
            "initial_paths": initial_polys,
            "optimal_path": opt_poly,
            "initial_distance_m": initial_dist,
            "optimal_distance_m": optimal["distance_m"],
            "initial_minutes": initial_min,
            "optimal_minutes": optimal["walk_minutes"],
        })

    avg_init = round(sum(i["initial_distance_m"] for i in items) / len(items)) if items else 0
    avg_opt = round(sum(i["optimal_distance_m"] for i in items) / len(items)) if items else 0
    return {
        "pairs": items,
        "summary": {
            "pair_count": len(items),
            "avg_initial_distance_m": avg_init,
            "avg_optimal_distance_m": avg_opt,
            "saved_percent": round((1 - avg_opt / avg_init) * 100) if avg_init else 0,
        },
    }


@app.get("/demo/user-paths")
def get_demo_user_paths():
    all_paths = _load_all_user_paths()
    if DEMO_STAGE == "initial":
        active: list[dict[str, Any]] = []
    elif DEMO_STAGE == "growing":
        active = all_paths[: max(1, len(all_paths) // 2)]
    else:
        active = all_paths
    latest_id = all_paths[-1]["id"] if all_paths else None
    return {
        "stage": DEMO_STAGE,
        "count": len(active),
        "total": len(all_paths),
        "paths": [
            {
                "id": rec["id"],
                "memo": rec.get("memo") or "사용자 제보 보행로",
                "path": rec.get("path") or [],
                "is_latest": rec["id"] == latest_id,
            }
            for rec in active
            if rec.get("path") and len(rec["path"]) >= 2
        ],
    }


def route_selections_db() -> sqlite3.Connection:
    connection = sqlite3.connect(ROUTE_SELECTIONS_DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS route_selections (
            start_id TEXT NOT NULL,
            end_id TEXT NOT NULL,
            route_key TEXT NOT NULL,
            selection_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (start_id, end_id, route_key)
        )
        """
    )
    return connection


def _get_route_selection_counts(start_id: str, end_id: str) -> dict[str, int]:
    if not ROUTE_SELECTIONS_DB_PATH.exists():
        return {}
    with closing(route_selections_db()) as connection:
        rows = connection.execute(
            "SELECT route_key, selection_count FROM route_selections WHERE start_id = ? AND end_id = ?",
            (start_id, end_id),
        ).fetchall()
    return {str(row["route_key"]): int(row["selection_count"]) for row in rows}


def _record_route_selection(start_id: str, end_id: str, route_key: str) -> int:
    with closing(route_selections_db()) as connection, connection:
        connection.execute(
            """
            INSERT INTO route_selections (start_id, end_id, route_key, selection_count, updated_at)
            VALUES (?, ?, ?, 1, CURRENT_TIMESTAMP)
            ON CONFLICT(start_id, end_id, route_key) DO UPDATE SET
                selection_count = selection_count + 1,
                updated_at = CURRENT_TIMESTAMP
            """,
            (start_id, end_id, route_key),
        )
        row = connection.execute(
            "SELECT selection_count FROM route_selections WHERE start_id = ? AND end_id = ? AND route_key = ?",
            (start_id, end_id, route_key),
        ).fetchone()
    return int(row["selection_count"]) if row else 1


def _rank_unified_routes(
    start_id: str, end_id: str, routes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    counts = {} if DEMO_STAGE != "normal" else _get_route_selection_counts(start_id, end_id)
    demo_presets = {
        "initial": [],
        "growing": [14, 9, 5, 2],
        "optimized": [128, 42, 19, 8],
    }.get(DEMO_STAGE)
    indexed = []
    for idx, route in enumerate(routes):
        key = route.get("route_key") or f"route-{idx}"
        if demo_presets is not None:
            count = demo_presets[idx] if idx < len(demo_presets) else 0
        else:
            count = counts.get(key, 0)
        enriched = {
            **route,
            "route_key": key,
            "selection_count": count,
            "start_building_id": start_id,
            "end_building_id": end_id,
            "is_popular": False,
        }
        indexed.append((idx, count, enriched))
    indexed.sort(key=lambda item: (-item[1], item[0]))
    ranked = [item[2] for item in indexed]
    if ranked and ranked[0]["selection_count"] > 0:
        ranked[0]["is_popular"] = True
        if "인기 추천" not in ranked[0].get("tags", []):
            ranked[0]["tags"] = ["인기 추천", *ranked[0].get("tags", [])]
    return ranked


@app.post("/route/select")
def select_route(req: RouteSelectRequest):
    start_canon = _canonical_building_id(req.start_building_id)
    end_canon = _canonical_building_id(req.end_building_id)
    count = _record_route_selection(start_canon, end_canon, req.route_key)
    return {
        "status": "ok",
        "start_building_id": start_canon,
        "end_building_id": end_canon,
        "route_key": req.route_key,
        "selection_count": count,
    }


@app.post("/route/search")
def route_search_post(req: RouteRequest):
    return _route_with_campus_guide(
        req.start_building_id,
        req.end_building_id,
        facility_id=req.facility_id,
        mode=req.mode,
        start_floor=req.start_floor,
        end_floor=req.end_floor,
        strict_errors=True,
    )


@app.get("/route/search")
def route_search(
    start: str,
    end: str,
    facility_id: str | None = None,
    mode: str = "SHORTEST",
    start_floor: str | None = None,
    end_floor: str | None = None,
):
    return _route_with_campus_guide(
        start, end, facility_id=facility_id, mode=mode, start_floor=start_floor, end_floor=end_floor,
    )
