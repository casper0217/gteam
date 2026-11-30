import json
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"


def read(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def test_all_facilities_have_distinct_ids_and_matching_sources():
    catalog = read("buildings.json")
    sources = read("sources.json")
    assert sources["data_version"] == catalog["data_version"]
    by_id = {row["id"]: row for row in sources["sources"]}
    assert len(by_id) == len(sources["sources"])
    seen = set()
    for building in catalog["buildings"]:
        for facility in building["facilities"]:
            assert facility["id"] not in seen
            seen.add(facility["id"])
            assert facility["source_refs"]
            for key in facility["source_refs"]:
                assert by_id[key]["building_id"] == building["id"]
                assert by_id[key]["rows"]


def test_pilot_facility_locations_and_services():
    facilities = {b["id"]: b["facilities"] for b in read("buildings.json")["buildings"]}
    mj = facilities["myeongjin"]
    main = facilities["main"]
    assert [(f["name"], f["floor"]) for f in mj if "출력" in f["aliases"]] == [("프린터기", "1층")]
    assert {f["floor"] for f in mj if f["name"] == "여자화장실"} == {"2층", "3층"}
    assert [(f["name"], f["floor"]) for f in main if "우산 대여" in f["services"]] == [("학생서비스센터", "3층")]
    for records, name, floor in [(mj, "우체국", "1층"), (main, "카페 ING", None)]:
        assert [(f["area"], f["floor"]) for f in records if f["name"] == name] == [("outdoor", floor)]


def test_campus_videos_are_official_and_complete():
    data = read("campus_video_sources.json")
    assert data["schema_version"] == 1
    ids = [video["id"] for video in data["videos"]]
    assert len(ids) == len(set(ids))
    for video in data["videos"]:
        for key in ("title", "url", "publisher", "published_on", "description_summary"):
            assert video[key], key
        assert video["url"].startswith("https://www.youtube.com/watch?v=")
        assert video["publisher"].startswith("동국대학교")
