"""동국대학교 서울캠퍼스 통합 인텔리전스 데이터 생성·고도화 스크립트.

공식 캠퍼스맵 스냅샷(42개 건물·104개 시설), 카카오 로드뷰 출입구 조사,
네이버 위성+카카오 스카이뷰+로드뷰 교차 구간, 실내 연결통로·엘리베이터,
학생 별칭 및 OSINT 접근성 참고 자료를 하나로 통합해 `data/campus_intelligence.json`을 생성합니다.

`--fetch-apis` 옵션을 주면 `.env`에 설정된 카카오(로컬 REST), 네이버(지역검색 또는 NCP Reverse Geocode),
티맵(POI 정문 좌표 frontLat/frontLon) API로 외부 검증 데이터를 추가 수집합니다.
(구글 API는 사용하지 않습니다.)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

# 재학생·교내 안내에서 널리 쓰이는 공식/관용 별칭
STUDENT_ALIASES: dict[str, list[str]] = {
    "B22": ["명진"],
    "B1": ["본관"],
    "B23": ["만해"],
    "B24": ["법관", "법학"],
    "B28": ["혜화"],
    "B53": ["혜화별관"],
    "B31": ["경관", "디플렉스", "D-Flex"],
    "B32": ["사과관"],
    "B33": ["문관"],
    "B34": ["학술"],
    "B35": ["다향"],
    "B29": ["학림"],
    "B30": ["학관"],
    "B41": ["정문관Q", "정보문화관큐"],
    "B40": ["정문관P", "정보문화관피"],
    "B26": ["원흥관", "원흥"],
    "B27": ["원흥2"],
    "B50": ["남산학사", "기숙사"],
    "B51": ["신공"],
    "B25": ["과학"],
    "B46": ["중도", "도서관"],
    "B42": ["상록", "학식"],
    "B60": ["혜화문", "중문"],
    "B59": ["동대정문"],
    "B61": ["동대후문"],
}

OSINT_ACCESSIBILITY_NOTES: dict[str, list[dict[str, str]]] = {
    "B59": [
        {
            "kind": "transit_escalator",
            "note": "지하철 3호선 동대입구역 6번 출구 방면에서 캠퍼스 초입으로 이어지는 야외 에스컬레이터 동선이 운영됨(출근·등교 시간 혼잡 주의).",
            "verification_status": "osint_reference",
        }
    ],
    "B22": [
        {
            "kind": "barrier_note",
            "note": "노후 석조 건물 특성상 출입구 단차 및 내부 계단이 있어 보행 약자 이동 시 사전 확인 필요.",
            "verification_status": "osint_reference",
        }
    ],
    "B30": [
        {
            "kind": "barrier_note",
            "note": "구건물 구조상 엘리베이터 및 무계단 접근 제약이 보고된 바 있어 사전 확인 필요.",
            "verification_status": "osint_reference",
        }
    ],
    "B25": [
        {
            "kind": "barrier_note",
            "note": "노후 건물 구간으로 엘리베이터·경사로 접근성 사전 확인 필요.",
            "verification_status": "osint_reference",
        }
    ],
    "B31": [
        {
            "kind": "elevator_osint",
            "note": "경영관 내부 승강기 및 B1층 D-Flex 복합 공간(식당·카페·편의점) 운영. 문화관 3층↔경영관 2층 구름다리 연결.",
            "verification_status": "osint_reference",
        }
    ],
    "B32": [
        {
            "kind": "elevator_osint",
            "note": "비교적 신축·리모델링 대형 건물군으로 내부 엘리베이터 보유(정차층·무계단 입구는 현장 확인 필요).",
            "verification_status": "osint_reference",
        }
    ],
    "B28": [
        {
            "kind": "elevator_osint",
            "note": "혜화관 4층↔만해관 정각교 연결. 내부 엘리베이터 보유(정차층·입구 단차는 현장 확인 필요).",
            "verification_status": "osint_reference",
        }
    ],
    "B24": [
        {
            "kind": "elevator_osint",
            "note": "법학관 내부 엘리베이터 보유(정차층·출입구 단차는 현장 확인 필요).",
            "verification_status": "osint_reference",
        }
    ],
    "B51": [
        {
            "kind": "elevator_osint",
            "note": "신공학관 엘리베이터 3대 안내(공식 캠퍼스맵 기준). 고층부(9~10층) 이동 시 활용.",
            "verification_status": "official_map",
        }
    ],
}

CAMPUS_WIDE_OSINT = [
    {
        "id": "dongguk-univ-station-escalator",
        "title": "동대입구역 6번 출구 야외 에스컬레이터",
        "summary": "3호선 동대입구역 방면에서 캠퍼스 고지대로 진입하는 주요 에스컬레이터 동선. 등교 시간대 혼잡 및 우천·점검 시 중단 가능성 있음.",
        "verification_status": "osint_reference",
    },
    {
        "id": "disability-support-center",
        "title": "동국대학교 장애학생지원센터 이동편의 지원",
        "summary": "보행 약자 대상 맞춤형 이동 동선 안내(MAP), 휠체어·목발 등 보조기기 대여, 도서관 도서 배달 서비스 운영.",
        "verification_status": "osint_reference",
    },
]

_LOGGED_ERRORS: set[str] = set()


def _log_once(tag: str, message: str) -> None:
    if tag not in _LOGGED_ERRORS:
        _LOGGED_ERRORS.add(tag)
        print(f"[API 경고:{tag}] {message}")


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def read_json(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def _clean_query_name(name: str) -> str:
    return re.sub(r"\([^)]*\)", "", name).strip()


def _distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    rad = math.pi / 180.0
    dy = (lat2 - lat1) * rad
    dx = (lng2 - lng1) * rad * math.cos(lat1 * rad)
    return 6371000.0 * math.hypot(dx, dy)


def _name_match_score(candidate_name: str, target_base: str) -> int:
    """높을수록 정확한 건물 매칭. ATM·부속 POI 및 '과학관'↔'사회과학관' 오매칭 방지."""
    c = "".join(candidate_name.casefold().split())
    t = "".join(target_base.casefold().split())
    if not c or not t:
        return 0
    if "동국" not in c:
        return -10
    if t == "과학관" and "사회과학관" in c:
        return -5
    if t in {"정문", "후문"} and t not in c:
        return -5
    sub_poi_penalty = -2 if any(k in c for k in ("365", "atm", "은행", "주차장", "편의점", "카페")) else 0
    if c.endswith(t):
        return 3 + sub_poi_penalty
    if t in c:
        return 2 + sub_poi_penalty
    return 1 + sub_poi_penalty


def parse_floor_info(raw_text: str) -> list[dict[str, Any]]:
    if not raw_text:
        return []
    entries: list[dict[str, Any]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip().lstrip("·•- ").strip()
        if not line or ":" not in line:
            continue
        floor_raw, items_raw = line.split(":", 1)
        floor_raw = floor_raw.strip()
        items = [item.strip() for item in items_raw.split(",") if item.strip()]
        if not items:
            continue

        area = "unspecified"
        floor_val: str | None = floor_raw
        if "야외" in floor_raw:
            area = "outdoor"
            cleaned = floor_raw.replace("야외", "").strip()
            floor_val = cleaned or None
        elif "옥외" in floor_raw:
            area = "outdoor"
            floor_val = None
        elif "옥상" in floor_raw:
            area = "outdoor"
            floor_val = "옥상"

        entries.append({
            "floor_raw": floor_raw,
            "floor": floor_val,
            "area": area,
            "items": items,
        })
    return entries


def parse_amenities(raw_text: str) -> list[dict[str, str]]:
    if not raw_text:
        return []
    out: list[dict[str, str]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip().lstrip("·•- ").strip()
        if not line:
            continue
        if ":" in line:
            cat, detail = line.split(":", 1)
            out.append({"category": cat.strip(), "detail": detail.strip()})
        else:
            out.append({"category": "기타", "detail": line})
    return out


def fetch_kakao_local(name: str, lat: float, lng: float) -> dict[str, Any] | None:
    key = os.getenv("KAKAO_REST_API_KEY", "").strip()
    if not key:
        return None
    base_name = _clean_query_name(name)
    params = {
        "query": f"동국대학교 {base_name}",
        "x": f"{lng:.6f}",
        "y": f"{lat:.6f}",
        "radius": 500,
        "size": 10,
    }
    try:
        req = Request(
            "https://dapi.kakao.com/v2/local/search/keyword.json?" + urlencode(params),
            headers={"Authorization": "KakaoAK " + key},
        )
        with urlopen(req, timeout=6) as resp:
            data = json.load(resp)
    except HTTPError as exc:
        _log_once("kakao_local", f"HTTP {exc.code} {exc.reason}")
        return None
    except (OSError, ValueError) as exc:
        _log_once("kakao_local", str(exc))
        return None

    docs = data.get("documents") or []
    scored: list[tuple[int, float, dict[str, Any]]] = []
    for doc in docs:
        pname = doc.get("place_name") or ""
        score = _name_match_score(pname, base_name)
        if score <= 0:
            continue
        try:
            dlat, dlng = float(doc["y"]), float(doc["x"])
            dist = _distance_m(lat, lng, dlat, dlng)
        except (KeyError, TypeError, ValueError):
            continue
        if dist > 300:
            continue
        scored.append((score, dist, doc))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    _, dist, top = scored[0]
    return {
        "place_name": top.get("place_name"),
        "road_address": top.get("road_address_name"),
        "address": top.get("address_name"),
        "category": top.get("category_name"),
        "place_url": top.get("place_url"),
        "latitude": float(top["y"]),
        "longitude": float(top["x"]),
        "distance_from_school_pin_m": round(dist, 1),
    }


def fetch_naver_local(name: str, lat: float, lng: float) -> dict[str, Any] | None:
    cid = os.getenv("NAVER_MAP_CLIENT_ID", "").strip()
    secret = os.getenv("NAVER_MAP_CLIENT_SECRET", "").strip()
    if not cid or not secret:
        return None
    base_name = _clean_query_name(name)

    # 1) 네이버 개발자센터 지역검색 API 시도
    params = {"query": f"동국대학교 {base_name}", "display": 5}
    try:
        req = Request(
            "https://openapi.naver.com/v1/search/local.json?" + urlencode(params),
            headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": secret},
        )
        with urlopen(req, timeout=6) as resp:
            data = json.load(resp)
        items = data.get("items") or []
        for item in items:
            title = re.sub(r"<[^>]+>", "", item.get("title", ""))
            if _name_match_score(title, base_name) > 0:
                return {
                    "source": "naver_developers_local",
                    "title": title,
                    "category": item.get("category"),
                    "road_address": item.get("roadAddress"),
                    "address": item.get("address"),
                    "link": item.get("link"),
                }
        return None
    except HTTPError as exc:
        if exc.code != 401:
            _log_once("naver_local", f"Naver Search HTTP {exc.code} {exc.reason}")
            return None
    except (OSError, ValueError) as exc:
        _log_once("naver_local", str(exc))
        return None

    # 2) 401이면 네이버 클라우드 플랫폼(NCP) Maps Reverse Geocode API 자동 폴백
    ncp_params = {
        "coords": f"{lng:.6f},{lat:.6f}",
        "output": "json",
        "orders": "roadaddr,addr",
    }
    for host in ("maps.apigw.ntruss.com", "naveropenapi.apigw.ntruss.com"):
        try:
            req = Request(
                f"https://{host}/map-reversegeocode/v2/gc?" + urlencode(ncp_params),
                headers={
                    "X-NCP-APIGW-API-KEY-ID": cid,
                    "X-NCP-APIGW-API-KEY": secret,
                },
            )
            with urlopen(req, timeout=6) as resp:
                data = json.load(resp)
            results = data.get("results") or []
            if not results:
                return None
            r = results[0]
            region = r.get("region") or {}
            land = r.get("land") or {}
            area_parts = [
                (region.get(f"area{i}") or {}).get("name", "")
                for i in (1, 2, 3, 4)
            ]
            road_parts = [
                land.get("name", ""),
                land.get("number1", ""),
                ("-" + land["number2"]) if land.get("number2") else "",
            ]
            building_name = (land.get("addition0") or {}).get("value", "")
            return {
                "source": "naver_cloud_reverse_geocode",
                "building_name": building_name or None,
                "road_address": " ".join(p for p in [*area_parts[:2], "".join(road_parts)] if p).strip(),
                "area": " ".join(p for p in area_parts if p).strip(),
            }
        except HTTPError as exc:
            _log_once(f"naver_ncp_{host}", f"NCP {host} HTTP {exc.code} {exc.reason}")
        except (OSError, ValueError) as exc:
            _log_once(f"naver_ncp_{host}", str(exc))
    return None


def fetch_tmap_poi(name: str, lat: float, lng: float) -> dict[str, Any] | None:
    """TMAP POI API에서 건물 중심(noorLat/noorLon)과 정문·출입구 좌표(frontLat/frontLon)를 조회합니다."""
    key = os.getenv("TMAP_APP_KEY", "").strip()
    if not key:
        return None
    base_name = _clean_query_name(name)
    params = {
        "version": 1,
        "searchKeyword": f"동국대학교 {base_name}",
        "searchtypCd": "R",
        "centerLat": f"{lat:.6f}",
        "centerLon": f"{lng:.6f}",
        "radius": 1,
        "count": 10,
        "reqCoordType": "WGS84GEO",
        "resCoordType": "WGS84GEO",
    }
    try:
        req = Request(
            "https://apis.openapi.sk.com/tmap/pois?" + urlencode(params),
            headers={"appKey": key, "Accept": "application/json"},
        )
        with urlopen(req, timeout=6) as resp:
            raw_body = resp.read().decode("utf-8").strip()
            if not raw_body:
                return None
            data = json.loads(raw_body)
    except HTTPError as exc:
        _log_once("tmap_poi", f"HTTP {exc.code} {exc.reason}")
        return None
    except (OSError, ValueError) as exc:
        _log_once("tmap_poi", str(exc))
        return None

    pois = (data.get("searchPoiInfo") or {}).get("pois", {}).get("poi") or []
    scored: list[tuple[int, float, dict[str, Any]]] = []
    for poi in pois:
        pname = poi.get("name") or ""
        score = _name_match_score(pname, base_name)
        if score <= 0:
            continue
        try:
            plat = float(poi.get("frontLat") or poi.get("noorLat"))
            plng = float(poi.get("frontLon") or poi.get("noorLon"))
            dist = _distance_m(lat, lng, plat, plng)
        except (TypeError, ValueError):
            continue
        if dist > 300:
            continue
        scored.append((score, dist, poi))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    _, dist, top = scored[0]
    return {
        "name": top.get("name"),
        "front_entrance_point": {
            "latitude": float(top["frontLat"]),
            "longitude": float(top["frontLon"]),
        } if top.get("frontLat") and top.get("frontLon") else None,
        "center_point": {
            "latitude": float(top["noorLat"]),
            "longitude": float(top["noorLon"]),
        } if top.get("noorLat") and top.get("noorLon") else None,
        "upper_biz": top.get("upperBizName"),
        "detail_biz": top.get("detailBizName"),
        "distance_from_school_pin_m": round(dist, 1),
    }


def build_intelligence(fetch_apis: bool = False) -> dict[str, Any]:
    snapshot = read_json("campus_map_snapshot.json")
    catalog = read_json("buildings.json")
    access_survey = read_json("campus_access_survey.json")
    corridor_survey = read_json("campus_corridor_survey.json")
    indoor = read_json("indoor_access.json")
    walks = indoor.get("documented_walks", [])
    survey_areas = indoor.get("survey_areas", [])
    cached = DATA / "campus_intelligence.json"
    previous = {
        row["id"]: row.get("external_apis", {})
        for row in read_json(cached.name)["buildings"]
    } if not fetch_apis and cached.exists() else {}

    access_by_id = {row["building_id"]: row for row in access_survey["records"]}
    catalog_by_name = {b["name"]: b for b in catalog["buildings"]}

    corridors_by_building: dict[str, list[dict[str, Any]]] = {}
    for corridor in corridor_survey["corridors"]:
        for bid in corridor["building_ids"]:
            corridors_by_building.setdefault(bid, []).append({
                "id": corridor["id"],
                "name": corridor["name"],
                "status": corridor["status"],
                "usable_for_routing": corridor["usable_for_routing"],
                "aerial_observation": corridor["aerial_observation"],
                "ground_observation": corridor["ground_observation"],
                "unresolved": corridor["unresolved"],
            })

    buildings_out: list[dict[str, Any]] = []
    for b in snapshot["buildings"]:
        bid = b["id"]
        name = b["name"]
        lat = float(b["latitude"]) if b.get("latitude") else None
        lng = float(b["longitude"]) if b.get("longitude") else None

        cat_entry = catalog_by_name.get(name)
        aliases = sorted(
            set(STUDENT_ALIASES.get(bid, []))
            | set(cat_entry["aliases"] if cat_entry else [])
        )

        floors = parse_floor_info(b.get("floor_info") or "")
        amenities = parse_amenities(b.get("amenities") or "")

        connections = [
            c for c in indoor["connections"]
            if c["from"] == name or c["to"] == name
        ]
        elevators = [
            e for e in indoor["elevators"]
            if e["building"] == name
        ]

        survey = access_by_id.get(bid)
        roadview_summary = None
        if survey:
            roadview_summary = {
                "observation_type": survey["observation_type"],
                "capture_month": survey["capture_month_as_displayed"],
                "entrance_label": survey["entrance_label"],
                "entrance_point": survey["entrance_point"],
                "approach_observation": survey["approach_observation"],
                "access_notes": survey["access_notes"],
                "step_free": survey["step_free"],
                "currently_open": survey["currently_open"],
                "usable_as_route_node": survey["usable_as_route_node"],
                "roadview_url": survey["roadview_url"],
                "evidence_panorama_id": survey["evidence_panorama_id"],
            }

        map_links: dict[str, str] = {}
        if lat is not None and lng is not None:
            map_links = {
                "kakao_roadview": f"https://map.kakao.com/link/roadview/{lat},{lng}",
                "kakao_map": f"https://map.kakao.com/link/map/{name},{lat},{lng}",
                "naver_map": f"https://map.naver.com/p/?c={lng},{lat},18,0,0,0,dh",
                "school_detail": b.get("source_url", ""),
            }

        external_apis: dict[str, Any] = {
            key: previous.get(bid, {}).get(key) for key in ("kakao_local", "naver_local", "tmap_poi")
        }
        if fetch_apis and lat is not None and lng is not None:
            external_apis["kakao_local"] = fetch_kakao_local(name, lat, lng)
            external_apis["naver_local"] = fetch_naver_local(name, lat, lng)
            external_apis["tmap_poi"] = fetch_tmap_poi(name, lat, lng)
            time.sleep(0.1)

        buildings_out.append({
            "id": bid,
            "catalog_id": cat_entry["id"] if cat_entry else None,
            "map_no": b["map_no"],
            "name": name,
            "aliases": aliases,
            "point": {"latitude": lat, "longitude": lng} if lat is not None and lng is not None else None,
            "floors": floors,
            "amenities": amenities,
            "indoor_connections": connections,
            "elevators": elevators,
            "documented_walks": [
                route["id"] for route in walks
                if bid in (route["from"]["building_id"], route["to"]["building_id"])
            ],
            "survey_areas": [area["id"] for area in survey_areas if bid in area["building_ids"]],
            "roadview_survey": roadview_summary,
            "aerial_corridors": corridors_by_building.get(bid, []),
            "osint_accessibility": OSINT_ACCESSIBILITY_NOTES.get(bid, []),
            "map_links": map_links,
            "external_apis": external_apis,
        })

    return {
        "schema_version": 1,
        "data_version": catalog["data_version"],
        "providers_policy": {
            "enabled": ["kakao", "naver", "tmap", "dongguk_official", "osint_reference"],
            "excluded": ["google"],
        },
        "campus_wide_osint": CAMPUS_WIDE_OSINT,
        "stats": {
            "total_buildings": len(buildings_out),
            "buildings_with_floor_info": sum(1 for b in buildings_out if b["floors"]),
            "buildings_with_roadview_survey": sum(1 for b in buildings_out if b["roadview_survey"]),
            "buildings_with_indoor_connections": sum(1 for b in buildings_out if b["indoor_connections"]),
            "total_corridors": len(corridor_survey["corridors"]),
            "documented_connections": len(indoor["connections"]),
            "documented_walks": len(walks),
            "public_document_survey_areas": len(survey_areas),
            "kakao_local_matched": sum(1 for b in buildings_out if b["external_apis"]["kakao_local"]),
            "naver_local_matched": sum(1 for b in buildings_out if b["external_apis"]["naver_local"]),
            "tmap_poi_matched": sum(1 for b in buildings_out if b["external_apis"]["tmap_poi"]),
        },
        "buildings": buildings_out,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="동국대 통합 캠퍼스 인텔리전스 JSON 생성")
    parser.add_argument(
        "--fetch-apis",
        action="store_true",
        help=".env의 카카오/네이버/티맵 API 키로 외부 POI·출입구 좌표를 함께 수집합니다.",
    )
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    result = build_intelligence(fetch_apis=args.fetch_apis)
    out_path = DATA / "campus_intelligence.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({result['stats']})")


if __name__ == "__main__":
    main()
