import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from dongguk_guide import menus, shortcuts
from dongguk_guide.campus3d import ShortcutData

DATA = Path(__file__).resolve().parents[2] / "data"
app = FastAPI(title="동국길잡이")
app.mount("/campus_videos", StaticFiles(directory=DATA / "campus_videos"), name="campus_videos")


def read(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


catalog = read("buildings.json")
sources = {item["id"]: item for item in read("sources.json")["sources"]}
snapshot = read("campus_map_snapshot.json")
videos = read("campus_video_sources.json")
passages = read("building_passages.json")


def floor_guide(start_id, end_id):
    """영상에서 확인한 건물 간 이동 순서 중 출발→도착 구간을 층 정보와 함께 반환합니다."""
    best = None
    for passage in passages["passages"]:
        points = passage["waypoints"]
        ids = [point["building_id"] for point in points]
        if start_id not in ids:
            continue
        # 출발 건물에 처음 들어선 지점부터 안내해야 건물 안 층 이동이 빠지지 않습니다.
        i = ids.index(start_id)
        j = next((k for k in range(i + 1, len(ids)) if ids[k] == end_id), None)
        if j is not None and (best is None or j - i < best[2] - best[1]):
            best = (passage, i, j)
    if not best:
        return None
    passage, i, j = best
    first, *rest = passage["waypoints"][i:j + 1]
    origin = passage.get("clip", {}).get("source_start")
    return {
        "title": passage["title"],
        "video": passage_video(passage, i, j),
        "steps": [{"text": text, "photo_url": photo_url(point),
                   "at": round(point["source_seconds"] - origin, 2) if origin is not None else None}
                  for text, point in
                  [(f"{first['place']}에서 출발합니다.", first), *((p["text"], p) for p in rest)]],
        "note": passages["note"],
    }


def passage_video(passage, i, j, lead=2.0, tail=2.5):
    """경로 연속 영상에서 i~j 지점 구간과, 영상 시각별 지도 위치(track)를 반환합니다."""
    clip = passage.get("clip")
    if not passage.get("video") or not clip:
        return None
    origin = clip["source_start"]
    length = clip["source_end"] - origin
    points = passage["waypoints"]
    return {
        "url": photo_url({"photo": passage["video"]}),
        "start": round(max(0.0, points[i]["source_seconds"] - origin - lead), 2),
        "end": round(min(length, points[j]["source_seconds"] - origin + tail), 2),
        "track": [[round(p["source_seconds"] - origin, 2), p["coordinate"]["latitude"], p["coordinate"]["longitude"]]
                  for p in points if p.get("coordinate")],
    }


def photo_url(item):
    return "/" + item["photo"] if item.get("photo") else None


def normalize(value):
    return "".join(value.casefold().split())


@app.get("/campus/buildings")
def buildings():
    return [{key: value for key, value in item.items() if key != "facilities"}
            for item in catalog["buildings"]]


@app.get("/facilities/search")
def search(q: str = Query(max_length=100), building_id: str | None = None, floor: str | None = None):
    term = normalize(q)
    results = []
    for building in catalog["buildings"]:
        if building_id and building["id"] != building_id:
            continue
        for facility in building["facilities"]:
            if floor and normalize(facility["floor"] or "") != normalize(floor):
                continue
            fields = [facility["name"], *facility["aliases"], *facility["services"]]
            if term and not any(term in normalize(field) for field in fields):
                continue
            results.append({
                **facility, "building_id": building["id"], "building_name": building["name"],
                "sources": [sources[key] for key in facility["source_refs"]],
            })
    cards = []
    if term and not building_id and not floor:
        synonyms = {"출력": "프린터기", "인쇄": "프린터기", "프린트": "프린터기"}
        card_term = synonyms.get(term, term)
        cards = [{**card, "menu_url": f"/menus/{card['id']}" if card["id"] in menus.CARD_SOURCES else None}
                 for card in snapshot["facilities"]
                 if any(card_term in normalize(card[key] or "")
                        for key in ("name", "category", "description"))]
    return {"data_version": catalog["data_version"], "facilities": results, "campus_map_cards": cards}


@app.get("/", response_class=HTMLResponse)
def home():
    return Path(__file__).with_name("classic.html").read_text(encoding="utf-8")

class Question(BaseModel):
    query: str = Field(min_length=1, max_length=100)


@app.get("/campus/pins")
def campus_pins():
    return [{key: b[key] for key in ("id", "name", "map_no", "latitude", "longitude")}
            for b in snapshot["buildings"]]


@app.get("/campus/videos")
def campus_videos():
    return videos


SHORTCUTS = DATA / "campus_shortcuts.json"


@app.get("/campus/3d", response_class=HTMLResponse)
def campus_3d_page():
    return Path(__file__).with_name("campus3d.html").read_text(encoding="utf-8")


@app.get("/campus/3d/data")
def campus_3d_data():
    """3D 편집기 배경: OSM 건물·길·지형, 캠퍼스맵 건물 위치, 영상 지름길 참고 경로."""
    return {
        **read("campus_osm_editor.json"),
        "pins": [{key: b[key] for key in ("id", "name", "latitude", "longitude")} for b in snapshot["buildings"]],
        "passages": [{"id": p["id"], "title": p["title"], "points": [
            {"place": w["place"], "floor": w["floor"], "building_id": w["building_id"],
             "latitude": w["coordinate"]["latitude"], "longitude": w["coordinate"]["longitude"]}
            for w in p["waypoints"] if w.get("coordinate")]} for p in passages["passages"]],
    }


@app.get("/campus/shortcuts")
def get_shortcuts():
    if not SHORTCUTS.exists():
        return ShortcutData().model_dump()
    return ShortcutData.model_validate_json(SHORTCUTS.read_text(encoding="utf-8")).model_dump()


@app.put("/campus/shortcuts")
def save_shortcuts(data: ShortcutData):
    # 저장 중 끊겨도 기존 파일이 깨지지 않도록 임시 파일에 쓴 뒤 바꿔 끼웁니다.
    temporary = SHORTCUTS.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(SHORTCUTS)
    return {"status": "saved", "nodes": len(data.nodes), "edges": len(data.edges)}


@app.get("/menus/{card_id}")
def card_menu(card_id: str):
    if card_id not in menus.CARD_SOURCES:
        raise HTTPException(404, "식단 정보가 없는 시설입니다.")
    try:
        return menus.menu_for_card(card_id)
    except (OSError, ValueError):
        return {"kind": "unavailable", "message": "학교 홈페이지에서 식단을 가져오지 못했습니다. 잠시 뒤 다시 시도해 주세요."}


@app.get("/menus/{card_id}/image")
def card_menu_image(card_id: str):
    try:
        image = menus.menu_image(card_id)
    except (OSError, ValueError):
        image = None
    if not image:
        raise HTTPException(404, "식단표 이미지를 찾지 못했습니다.")
    content, media_type = image
    return Response(content, media_type=media_type, headers={"Cache-Control": "public, max-age=1800"})


@app.get("/map/config")
def map_config():
    return {"javascript_key": os.getenv("KAKAO_JAVASCRIPT_KEY", "").strip()}


def chat_message(message):
    return {"message": message, "facilities": [], "campus_map_cards": []}


def resolve_building(text):
    return next((b for b in [*buildings(), *({**p, "aliases": []} for p in snapshot["buildings"])]
                 if any(normalize(name) in text for name in [b["name"], *b["aliases"]])), None)


@app.post("/chat/ask")
def ask(question: Question):
    phrase = normalize(question.query)
    building = next((b for b in buildings()
                     if any(normalize(name) in phrase for name in [b["name"], *b["aliases"]])), None)
    terms = {f["name"] for f in snapshot["facilities"]}
    if building:
        building_names = {normalize(name) for name in [building["name"], *building["aliases"]]}
        terms = {term for term in terms if normalize(term) not in building_names}
    terms.update(f["category"] for f in snapshot["facilities"] if f["category"])
    for b in catalog["buildings"]:
        for f in b["facilities"]:
            terms.update([f["name"], *f["aliases"], *f["services"]])
    terms.add('프린터')
    matches = sorted((t for t in terms if t and normalize(t) in phrase),
                     key=lambda t: (-len(normalize(t)), t))
    term = matches[0] if matches else question.query.strip()
    if any(word in phrase for word in ("가까운", "가장가까이")):
        building = resolve_building(phrase.partition("에서")[0])
        if not building:
            return chat_message("출발 건물과 시설을 함께 입력해 주세요. 예를 들어 ‘명진관에서 가까운 프린터’라고 물어보세요.")
        if not matches:
            return chat_message("찾으시는 시설 이름을 함께 입력해 주세요.")
        nearby = search(term, building_id=building["id"])["facilities"]
        if not nearby:
            if not os.getenv("KAKAO_REST_API_KEY", "").strip():
                return chat_message("시설 간 도보거리를 비교하려면 KAKAO_REST_API_KEY를 설정해 주세요.")
            candidates = [p for p in search(term)["campus_map_cards"] if p["latitude"] and p["longitude"]]
            origin = next((p for p in snapshot["buildings"] if p["name"] == building["name"]), None)
            if not candidates or not origin or not origin["latitude"] or not origin["longitude"]:
                return chat_message("거리 비교에 사용할 시설 또는 출발점 좌표가 없습니다.")
            lat, lng = float(origin["latitude"]), float(origin["longitude"])
            candidates.sort(key=lambda p: (float(p["latitude"]) - lat) ** 2
                            + ((float(p["longitude"]) - lng) * 0.79) ** 2)
            candidates = candidates[:3]
            with ThreadPoolExecutor(max_workers=3) as pool:
                routes = list(pool.map(lambda p: route_search(building["id"], p["id"]), candidates))
            ranked = [(route["distance_m"], i, route) for i, route in enumerate(routes) if route["status"] == "ok"]
            if not ranked:
                return chat_message("주변 후보의 도보 경로를 조회하지 못했습니다.")
            _, i, route = min(ranked)
            return {**chat_message(f"주변 후보 {len(candidates)}곳 중 경로를 조회한 {len(ranked)}곳에서 가장 가까운 시설입니다. {route['message']}"),
                    "campus_map_cards": [candidates[i]], "route": route}
        pin = next((b for b in snapshot["buildings"] if b["name"] == building["name"]), {})
        for item in nearby:
            item.update(latitude=pin.get("latitude"), longitude=pin.get("longitude"))
        return {**chat_message("출발 건물 안에 등록된 시설입니다. 건물 안 이동거리는 확인이 필요합니다."), "facilities": nearby}

    if any(word in phrase for word in ("가는길", "길찾", "길안내", "가는방법", "어떻게가", "경로", "길알려", "가고싶", "가려고", "까지가")):
        for separator in ("에서", "인데"):
            if separator in phrase:
                start_text, _, end_text = phrase.partition(separator)
                break
        else:
            start_text, end_text = "", phrase
        start = resolve_building(start_text)
        end = resolve_building(end_text)
        mode = "ACCESSIBLE" if "편한" in phrase or "편안한" in phrase else "SHORTEST"
        places = {p["name"]: p for p in snapshot["buildings"]}
        if end and end["name"] in places:
            candidates = [{**places[end["name"]], "category": "캠퍼스 장소", "description": ""}]
        else:
            candidates = search(term)["campus_map_cards"] if matches else []
        start_id = places.get(start["name"], start)["id"] if start else ""
        if not candidates:
            # 목적지를 알 수 없으면 채팅 안에 출발지·목적지 입력창을 띄웁니다.
            return {**chat_message("출발지와 목적지를 입력해 주세요. 목적지는 건물 이름이나 ‘프린터’, ‘식당’ 같은 시설 이름도 됩니다."),
                    "route_form": {"start_id": start_id}, "mode": mode}
        return {**chat_message("목적지를 확인하고 길찾기를 누르세요."),
                "campus_map_cards": candidates, "start_id": start_id, "mode": mode}

    data = search(term, building_id=building["id"] if building else None)
    if not matches:
        places = [b for b in snapshot["buildings"] if normalize(b["name"]) in phrase]
        if building and not places:
            places = [b for b in snapshot["buildings"] if b["name"] == building["name"]]
        if places:
            data["campus_map_cards"] = [
                {**place, "category": "캠퍼스 장소", "description": place["floor_info"]}
                for place in places
            ]
    pins = {b["name"]: b for b in snapshot["buildings"]}
    for f in data["facilities"]:
        pin = pins.get(f["building_name"], {})
        f.update(latitude=pin.get("latitude"), longitude=pin.get("longitude"))
    return data


@app.get("/route/search")
def route_search(start: str, end: str, mode: str = "SHORTEST"):
    if mode not in {"SHORTEST", "ACCESSIBLE", "BROAD_FIRST"}:
        return {"status": "invalid_mode", "message": "지원하지 않는 경로 옵션입니다."}
    pins = {p["id"]: p for p in snapshot["buildings"]}
    by_name = {p["name"]: p for p in pins.values()}
    pins.update({p["id"]: p for p in snapshot["facilities"]})
    pins.update({b["id"]: by_name.get(b["name"]) for b in buildings()})
    origin, destination = pins.get(start), pins.get(end)
    if not origin or not destination:
        return {"status": "unknown", "message": "출발지와 목적지 좌표를 확인해 주세요."}
    if origin["id"] == destination["id"]:
        return {"status": "same_building", "message": "출발지와 목적지가 같은 건물입니다."}
    result = walk_route(origin, destination, mode)
    result["endpoints"] = [
        {"name": point["name"], "latitude": point["latitude"], "longitude": point["longitude"]}
        for point in (origin, destination) if point["latitude"] and point["longitude"]
    ]
    guide = floor_guide(origin["id"], destination["id"])
    if guide:
        result["floor_guide"] = guide
    # 지름길 우선: 영상에서 확인한 건물·층 지름길이 들어간 최소 경로가 있으면 그것을 먼저 안내합니다.
    if origin["latitude"] and origin["longitude"] and destination["latitude"] and destination["longitude"]:
        shortcut = shortcuts.router().route(origin, destination)
        if shortcut:
            result["shortcut"] = shortcut
            result["kakao_message"] = result.get("message")
            floors = f" · 층 이동 {shortcut['floor_changes']}번" if shortcut["floor_changes"] else ""
            result["message"] = (f"지름길 경로: {origin['name']} → {destination['name']} · 약 {shortcut['distance_m']}m"
                                 f" · 약 {shortcut['minutes']}분{floors}")
    return result


def walk_route(origin, destination, mode):
    key = os.getenv("KAKAO_REST_API_KEY", "").strip()
    if not key:
        return {"status": "missing_key", "message": "도보 경로 조회를 위해 .env에 KAKAO_REST_API_KEY를 설정해 주세요."}
    params = {"start_x": origin["longitude"], "start_y": origin["latitude"],
              "end_x": destination["longitude"], "end_y": destination["latitude"], "route_mode": mode}
    if not all(params.values()):
        return {"status": "unknown", "message": "학교 자료에 출발지 또는 목적지 좌표가 없습니다."}
    try:
        request = Request("https://dapi.kakao.com/v2/routing/walk?" + urlencode(params),
                          headers={"Authorization": "KakaoAK " + key})
        with urlopen(request, timeout=8) as response:
            data = json.load(response)
    except (OSError, ValueError):
        return {"status": "provider_error", "message": "카카오 도보 경로 요청에 실패했습니다. 키와 카카오맵 사용 설정을 확인해 주세요."}
    if data.get("status") in {"START_LINK_NOT_FOUND", "END_LINK_NOT_FOUND", "ROUTE_RESULT_NOT_FOUND"}:
        points = [[float(p["longitude"]), float(p["latitude"])] for p in (origin, destination)]
        return {"status": "reference_line", "paths": [points], "guidance": [],
                "message": f"{origin['name']} → {destination['name']} · 직선 참고선. 실제 통행 가능 여부는 확인되지 않았습니다."}
    if data.get("status") != "OK":
        return {"status": "route_unavailable", "message": "카카오에서 두 지점 사이의 도보 경로를 찾지 못했습니다."}
    route = data["route"]
    distance = route["properties"]["totalDistance"]
    seconds = route["properties"]["totalTime"]
    steps = [step for leg in route["legs"] for step in leg["steps"]]
    return {
        "status": "ok", "distance_m": distance,
        "message": f"{origin['name']} → {destination['name']} · {distance}m · 약 {max(1, (seconds + 30) // 60)}분",
        "paths": [step.get("path", {}).get("points", []) for step in steps],
        "guidance": [step["properties"]["guidance"] for step in steps if step["properties"].get("guidance")],
    }
