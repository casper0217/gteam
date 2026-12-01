from datetime import date

import pytest

from dongguk_guide import classic_app as guide_app
from dongguk_guide import menus

# 각 사이트의 표·게시판 구조만 본뜬 작은 예시입니다.
COOP_PAGE = """
<table><tr><td><span class="menu_date">
  2026.11.29 ~ 2026.12.05</span></td></tr></table>
<table>
 <tr><td colspan="2">코너</td><td>일<br>11월 29일</td><td>월<br>11월 30일</td><td>화<br>12월 01일</td>
  <td>수<br>12월 02일</td><td>목<br>12월 03일</td><td>금<br>12월 04일</td><td>토<br>12월 05일</td></tr>
 <tr><td colspan="9" class="menu_st">상록원3층식당</td></tr>
 <tr><td rowspan=2 class="mft">집<br>밥</td><td class="mft">중식</td><td><span></span></td>
  <td><span>삼겹살김치찜(뚝)<br />(돼지:독일산)<br />샐러드</span><br><br><span>￦ 7,000</span></td>
  <td><span>차돌육개장(뚝)</span><br><br><span>￦ 7,000</span></td><td></td><td></td><td></td><td></td></tr>
 <tr><td class="mft">석식</td><td></td><td><span>쇠고기국밥(뚝)</span></td><td></td><td></td><td></td><td></td><td></td></tr>
 <tr><td colspan="9" class="menu_st">상록원1층식당(솥앤누들)</td></tr>
 <tr><td class="mft">메<br>뉴</td><td></td><td>참치마요솥밥 5,500원</td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
</table>
"""

DORM_LIST = """
<a href="/article/food/detail/218482?pageIndex=1&">
   동국대학교 남산학사 기숙사식당 주간 식단표 12월 1주차 (26.11.30~26.12.04)
</a>
<a href="/article/food/detail/218400?pageIndex=1&">
   동국대학교 남산학사 기숙사식당 주간 식단표 11월 4주차 (26.11.23~26.11.27)
</a>
"""

DFLEX_LIST = """
<a href="#none" onclick="goDetail(26767138);"><div class="mark"><span class="num">87</span></div>
 <div class="top"><p class="tit">
  동국대학교 경영관 D-Flex 식당 주간식단표[2026.11.30. ~ 2026.12.04.]</p></div>
 <div class="info"><span>2026.11.26.</span></div></a>
"""


def test_parse_coop_week_reads_corners_meals_and_days():
    week = menus.parse_coop_week(COOP_PAGE)
    assert week["dates"][0] == "2026-11-29" and week["dates"][1] == "2026-11-30"
    lunch = week["restaurants"]["상록원3층식당"]
    monday = [m for m in lunch if m["date"] == "2026-11-30"]
    assert monday[0] == {"date": "2026-11-30", "corner": "집밥", "meal": "중식",
                         "items": ["삼겹살김치찜(뚝)", "(돼지:독일산)", "샐러드"], "price": "￦ 7,000"}
    assert monday[1]["meal"] == "석식" and monday[1]["corner"] == "집밥"
    assert [m["date"] for m in lunch if m["meal"] == "중식"] == ["2026-11-30", "2026-12-01"]
    noodles = week["restaurants"]["상록원1층식당(솥앤누들)"]
    assert noodles[0]["meal"] == "" and noodles[0]["items"] == ["참치마요솥밥 5,500원"]


def test_latest_board_post_picks_current_week():
    dorm = menus.latest_board_post(DORM_LIST, "dorm", date(2026, 12, 2))
    assert dorm["id"] == "218482" and dorm["start"] == date(2026, 11, 30)
    # 주말에는 지난주가 아니라 다가오는 주를 고릅니다.
    assert menus.latest_board_post(DORM_LIST, "dorm", date(2026, 11, 28))["id"] == "218482"
    dflex = menus.latest_board_post(DFLEX_LIST, "dflex", date(2026, 11, 30))
    assert dflex["id"] == "26767138"
    assert dflex["title"] == "동국대학교 경영관 D-Flex 식당 주간식단표[2026.11.30. ~ 2026.12.04.]"


def test_menu_image_url_is_absolute():
    page = '<img src="/cmmn/fileView?path=/ckeditor//food&amp;physical=1795586070438.png&amp;contentType=image">'
    assert menus.menu_image_url(page, "https://dorm.dongguk.edu/article/food/detail/1") == \
        "https://dorm.dongguk.edu/cmmn/fileView?path=/ckeditor//food&physical=1795586070438.png&contentType=image"


def test_restaurant_cards_link_to_menus():
    cards = {card["id"]: card for card in guide_app.search("식당")["campus_map_cards"]}
    assert cards["F3"]["menu_url"] == "/menus/F3"
    assert cards["F2"]["menu_url"] == "/menus/F2"
    assert cards["F88"]["menu_url"] is None  # 노브랜드버거는 식단 출처가 없습니다.


def test_menu_for_card_uses_today(monkeypatch):
    monkeypatch.setattr(menus, "fetch", lambda url, encoding="utf-8": COOP_PAGE)
    monkeypatch.setattr(menus, "today", lambda: date(2026, 11, 30))
    menus._cache.clear()
    menu = menus.menu_for_card("F2")
    assert menu["kind"] == "text" and menu["restaurant"] == "상록원3층식당"
    assert [m["meal"] for m in menu["today_meals"]] == ["중식", "석식"]
    assert menus.menu_for_card("F88") is None
    menus._cache.clear()


def test_menu_endpoint_reports_fetch_failure(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("offline")
    monkeypatch.setattr(menus, "fetch", fail)
    menus._cache.clear()
    assert guide_app.card_menu("F3")["kind"] == "unavailable"
    with pytest.raises(guide_app.HTTPException):
        guide_app.card_menu("F88")


def test_image_type_ignores_wrong_server_label():
    assert menus.image_type(b"\x89PNG\r\n\x1a\n...") == "image/png"
    assert menus.image_type(b"\xff\xd8\xff\xe0...") == "image/jpeg"
    assert menus.image_type(b"<html>not an image") is None
