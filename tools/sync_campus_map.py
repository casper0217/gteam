"""Download the public cards listed on Dongguk University's Seoul campus map."""
import html
import json
import os
import re
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

BASE = "https://www.dongguk.edu"
INDEX = BASE + "/campus/map/seoul"
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "campus_map_snapshot.json"
# The listing uses the card's internal ID. Pin numbers repeat across categories.
LIST_ITEM = re.compile(
    r'<div\b[^>]*\bid="campusCate[^"]*"[^>]*>(?P<category>.*?)</div>'
    r'|<li\b[^>]*\bid="campus_list_(?P<kind>[BF])(?P<id>\d+)"[^>]*>'
    r'(?P<body>.*?)</li>', re.S
)


def get(url):
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "DonggukGuide/0.1"}), timeout=20) as response:
                return response.read().decode("utf-8-sig")
        except HTTPError as exc:
            if exc.code not in (500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 ** (attempt + 1))


def plain(value):
    value = re.sub(r"</?br\s*/?>|</p>", "\n", value or "", flags=re.I)
    return "\n".join(line.strip() for line in html.unescape(re.sub(r"<[^>]+>", "", value)).splitlines() if line.strip())


def listing():
    page = get(INDEX)
    counts = [int(x) for x in re.findall(r"검색결과\s*<span>(\d+)</span>\s*건", page)]
    category = None
    rows = []
    for match in LIST_ITEM.finditer(page):
        if match["category"] is not None:
            category = plain(match["category"])
            continue
        kind = match["kind"]
        title = re.search(r'<span class="cp_tit">(.*?)</span>', match["body"], re.S)
        number = re.search(r'<span class="cp_idx num">\s*(\d+)\s*</span>', match["body"])
        if not title or not number or (kind == "F" and not category):
            raise ValueError(f"Incomplete listing: {kind}{match['id']}")
        rows.append(dict(id=kind + match["id"], name=plain(title[1]), map_no=int(number[1]),
                         category=category if kind == "F" else None))
    actual = Counter(r["id"][0] for r in rows)
    if counts != [actual["B"], actual["F"]] or not all(counts) or len({r["id"] for r in rows}) != len(rows):
        raise ValueError(f"Unexpected list counts: {counts} vs {actual}")
    return rows


def detail(row):
    building = row["id"].startswith("B")
    kind, key = ("building", "campusmap_seq") if building else ("facility", "cf_seq")
    seq = row["id"][1:]
    url = f"{BASE}/ajax/campusMap/{kind}/detail?{key}={seq}"
    card = json.loads(get(url))
    if str(card.get(key)) != seq or not card.get("title_kor" if building else "title"):
        raise ValueError(f"Unexpected detail response for {row['id']}")
    photos = []
    for tag in card.get("campusFileList") or []:
        image = re.search(r"""\bsrc=['"]([^'"]+)""", tag)
        if image:
            photos.append(urljoin(BASE, html.unescape(image[1])))
    return {**row, "source_url": url, "latitude": card.get("latitude"), "longitude": card.get("longitude"),
            "description": plain(card.get("content")), "floor_info": plain(card.get("floor_info")),
            "amenities": plain(card.get("facility")), "photo_urls": photos}


def main():
    rows = listing()
    snapshot = {"source": INDEX, "retrieved_at": datetime.now(UTC).isoformat(), "buildings": [], "facilities": []}
    for i, row in enumerate(rows, 1):
        time.sleep(0.25)
        section = "buildings" if row["id"].startswith("B") else "facilities"
        snapshot[section].append(detail(row))
        if i % 25 == 0:
            print(f"{i}/{len(rows)}", flush=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=OUTPUT.parent, delete=False) as temp:
        json.dump(snapshot, temp, ensure_ascii=False, indent=2)
        temp.write("\n")
    os.replace(temp.name, OUTPUT)
    print(f"Saved {len(snapshot['buildings'])} building entries and {len(snapshot['facilities'])} facility entries.")


if __name__ == "__main__":
    main()
