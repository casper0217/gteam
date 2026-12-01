"""OpenStreetMap에서 동국대 서울캠퍼스 주변의 건물 윤곽·길·캠퍼스 경계를 받아 저장합니다.

결과: data/campus_osm_editor.json
- buildings: 윤곽 좌표, 층수(building:levels), 지하층수, 이름, 서울캠퍼스맵 건물 ID(좌표가 윤곽 안에 들면 연결)
- ways: 길(footway, steps, service 등)과 계단 여부
- campus: 캠퍼스 경계 윤곽

데이터 © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright)

사용법: python tools/fetch_osm_campus.py
"""

import json
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dongguk_guide.campus3d import build_campus_model  # noqa: E402

OVERPASS = "https://overpass-api.de/api/interpreter"
MIRROR = "https://overpass.kumi.systems/api/interpreter"
# 남, 서, 북, 동 (위도·경도)
BBOX = (37.5550, 126.9935, 37.5625, 127.0060)
QUERY = """
[out:json][timeout:90];
(
  way["building"]({bbox});
  relation["building"]({bbox});
  way["building:part"]({bbox});
  way["highway"]({bbox});
  way["amenity"="university"]({bbox});
  relation["amenity"="university"]({bbox});
);
out body geom;
"""


ELEVATION = "https://api.opentopodata.org/v1/srtm30m"
GRID = (18, 24)  # 행(남→북), 열(서→동). 약 45m 간격


def fetch_terrain():
    """캠퍼스 지형 높이 격자. SRTM 30m(NASA) 자료를 OpenTopoData 공개 API로 조회합니다."""
    south, west, north, east = BBOX
    rows, cols = GRID
    points = [(south + (north - south) * r / (rows - 1), west + (east - west) * c / (cols - 1))
              for r in range(rows) for c in range(cols)]
    heights = []
    for start in range(0, len(points), 100):
        chunk = points[start:start + 100]
        query = urlencode({"locations": "|".join(f"{lat:.6f},{lng:.6f}" for lat, lng in chunk)})
        request = Request(f"{ELEVATION}?{query}", headers={"User-Agent": "dongguk-guide/0.1"})
        with urlopen(request, timeout=60) as response:
            heights += [round(item["elevation"] or 0, 1) for item in json.load(response)["results"]]
        time.sleep(1.1)  # 공개 API 이용 한도(초당 1회)
    return {"south": south, "west": west, "north": north, "east": east, "rows": rows, "cols": cols,
            "heights": heights, "attribution": "SRTM 30m (NASA), OpenTopoData"}


def main():
    bbox = ",".join(str(value) for value in BBOX)
    raw = None
    for attempt, server in enumerate([OVERPASS, MIRROR, OVERPASS]):
        request = Request(server, data=urlencode({"data": QUERY.format(bbox=bbox)}).encode(),
                          headers={"User-Agent": "dongguk-guide/0.1 (campus wayfinding prototype)"})
        try:
            with urlopen(request, timeout=120) as response:
                raw = json.load(response)
            break
        except OSError as error:  # 공개 서버가 붐비면 502·504가 나므로 잠시 뒤 다른 서버로 다시 시도합니다.
            print(f"{server} 실패({error}), 다시 시도합니다.")
            time.sleep(5 * (attempt + 1))
    if raw is None:
        raise SystemExit("OpenStreetMap 자료를 받지 못했습니다. 잠시 뒤 다시 실행해 주세요.")
    pins = json.loads((ROOT / "data" / "campus_map_snapshot.json").read_text(encoding="utf-8"))["buildings"]
    model = build_campus_model(raw["elements"], pins)
    model["terrain"] = fetch_terrain()
    model.update({
        "fetched_on": date.today().isoformat(),
        "bbox": BBOX,
        "attribution": "© OpenStreetMap contributors (ODbL 1.0) · 지형: SRTM 30m (NASA), OpenTopoData",
        "license_url": "https://www.openstreetmap.org/copyright",
    })
    output = ROOT / "data" / "campus_osm_editor.json"
    output.write_text(json.dumps(model, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    matched = sum(1 for b in model["buildings"] if b["campus_id"])
    print(f"건물 {len(model['buildings'])}개(캠퍼스맵 연결 {matched}개), 길 {len(model['ways'])}개 → {output}")


if __name__ == "__main__":
    main()
