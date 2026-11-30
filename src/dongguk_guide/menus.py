"""동국대 공식 사이트의 주간 식단을 가져옵니다.

- 생협(상록원 1·2·3층): 주간 식단 HTML 표를 읽어 날짜별 메뉴 글로 바꿉니다.
- 남산학사 기숙사식당·경영관 D-Flex(웰스토리): 식단이 이미지로만 올라오므로
  이번 주 게시글을 찾아 식단표 이미지와 게시글 주소를 돌려줍니다.

학교 사이트에 부담을 주지 않도록 가져온 결과를 CACHE_SECONDS 동안 재사용합니다.
"""

from __future__ import annotations

import html
import re
import time
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin
from urllib.request import Request, urlopen

COOP_WEEK_URL = "https://dgucoop.dongguk.edu:44649/store/store.php?w=4&l=2"
DORM_LIST_URL = "https://dorm.dongguk.edu/article/food/list"
DORM_DETAIL_URL = "https://dorm.dongguk.edu/article/food/detail/{}"
DFLEX_LIST_URL = "https://www.dongguk.edu/article/FOODDFLEX/list"
DFLEX_DETAIL_URL = "https://www.dongguk.edu/article/FOODDFLEX/detail/{}"
CACHE_SECONDS = 30 * 60
KST = timezone(timedelta(hours=9))
USER_AGENT = "dongguk-guide/0.1 (campus wayfinding prototype)"

# 캠퍼스맵 식당 카드 ID → 식단 출처
CARD_SOURCES = {
    "F2": ("coop", "상록원3층식당"),
    "F89": ("coop", "상록원2층식당"),
    "F90": ("coop", "상록원1층식당(솥앤누들)"),
    "F3": ("dorm", None),
    "F242": ("dflex", None),
}

_cache: dict[str, tuple[float, object]] = {}


def today() -> date:
    return datetime.now(KST).date()


def fetch(url: str, encoding: str = "utf-8") -> str:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=8) as response:
        return response.read().decode(encoding, errors="replace")


def fetch_bytes(url: str) -> tuple[bytes, str]:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=8) as response:
        return response.read(), response.headers.get_content_type()


def cached(key: str, load):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = load()
    _cache[key] = (now, value)
    return value


# ── 생협 주간 식단 표 ────────────────────────────────────────────────

class _Rows(HTMLParser):
    """표의 행을 [(셀 텍스트, 속성), ...] 목록으로 모읍니다. <br>은 줄바꿈으로 바꿉니다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[tuple[str, dict]]] = []
        self.row: list[tuple[str, dict]] | None = None
        self.cell: list[str] | None = None
        self.attrs: dict = {}
        self.period = ""
        self._in_period = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell, self.attrs = [], attrs
        elif tag == "br" and self.cell is not None:
            self.cell.append("\n")
        elif tag == "span" and attrs.get("class") == "menu_date":
            self._in_period = True

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None and self.row is not None:
            self.row.append(("".join(self.cell), self.attrs))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "span":
            self._in_period = False

    def handle_data(self, data):
        if self._in_period:
            self.period += data
        if self.cell is not None:
            self.cell.append(data)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if line.strip()]


def parse_coop_week(page: str) -> dict:
    parser = _Rows()
    parser.feed(page)
    period = " ".join(parser.period.split())
    match = re.search(r"(\d{4})\.(\d{2})\.(\d{2})", period)
    if not match:
        raise ValueError("생협 주간 식단 기간을 찾지 못했습니다.")
    first = date(int(match[1]), int(match[2]), int(match[3]))
    days = [first + timedelta(days=k) for k in range(7)]

    restaurants: dict[str, list[dict]] = {}
    current = corner = None
    for row in parser.rows:
        if len(row) == 1 and row[0][1].get("class") == "menu_st":
            current = " ".join(row[0][0].split())
            restaurants[current] = []
            corner = None
            continue
        if current is None or len(row) not in (8, 9):
            continue
        cells = list(row)
        if len(cells) == 9:
            corner = "".join(cells.pop(0)[0].split())
        meal = "".join(cells.pop(0)[0].split())
        if meal == "메뉴":  # 솥앤누들처럼 끼니 구분 없이 메뉴판만 있는 식당
            meal = ""
        for day, (text, _) in zip(days, cells):
            items = _lines(text)
            if not items:
                continue
            price = next((line for line in items if line.startswith("￦")), None)
            restaurants[current].append({
                "date": day.isoformat(), "corner": corner or "", "meal": meal,
                "items": [line for line in items if line != price],
                "price": " ".join(price.split()) if price else None,
            })
    return {"period": period, "dates": [d.isoformat() for d in days], "restaurants": restaurants}


# ── 이미지로 올라오는 게시판 식단 ─────────────────────────────────────

def _range(text: str, pattern: str, century: str = "") -> tuple[date, date] | None:
    match = re.search(pattern, text)
    if not match:
        return None
    y1, m1, d1, y2, m2, d2 = match.groups()
    return (date(int(century + y1), int(m1), int(d1)), date(int(century + y2), int(m2), int(d2)))


def latest_board_post(page: str, kind: str, on: date) -> dict | None:
    if kind == "dorm":
        posts = re.findall(r'href="/article/food/detail/(\d+)[^"]*">(.*?)</a>', page, re.S)
        pattern, century = r"\((\d\d)\.(\d\d)\.(\d\d)\s*~\s*(\d\d)\.(\d\d)\.(\d\d)\)", "20"
    else:
        posts = re.findall(r'goDetail\((\d+)\);">(.*?)</a>', page, re.S)
        pattern, century = r"\[(\d{4})\.(\d\d)\.(\d\d)\.\s*~\s*(\d{4})\.(\d\d)\.(\d\d)\.\]", ""
    found = []
    for post_id, inner in posts:
        heading = re.search(r'<p class="tit">(.*?)</p>', inner, re.S)
        title = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", heading[1] if heading else inner)).split())
        span = _range(title, pattern, century)
        if span and "식단" in title:
            found.append({"id": post_id, "title": title, "start": span[0], "end": span[1]})
    if not found:
        return None
    # 오늘이 들어 있는 주를 먼저, 없으면(주말 등) 오늘 이후 가장 가까운 주, 그것도 없으면 가장 최근 주
    current = [p for p in found if p["start"] <= on <= p["end"]]
    upcoming = sorted((p for p in found if p["start"] > on), key=lambda p: p["start"])
    return (current or upcoming or sorted(found, key=lambda p: p["start"], reverse=True))[0]


def menu_image_url(page: str, base: str) -> str | None:
    match = re.search(r'src="(/cmmn/fileView\?path=/ckeditor/[^"]+?contentType=image)"', page)
    return urljoin(base, html.unescape(match[1])) if match else None


def board_menu(kind: str) -> dict:
    list_url, detail_url = (DORM_LIST_URL, DORM_DETAIL_URL) if kind == "dorm" else (DFLEX_LIST_URL, DFLEX_DETAIL_URL)
    post = latest_board_post(fetch(list_url), kind, today())
    if not post:
        raise ValueError("이번 주 식단표 게시글을 찾지 못했습니다.")
    url = detail_url.format(post["id"])
    image = menu_image_url(fetch(url), url)
    return {"title": post["title"], "post_url": url, "image_source": image,
            "start": post["start"].isoformat(), "end": post["end"].isoformat()}


# ── 카드별 식단 ───────────────────────────────────────────────────────

def coop_week() -> dict:
    return cached("coop", lambda: parse_coop_week(fetch(COOP_WEEK_URL, "euc-kr")))


def menu_for_card(card_id: str) -> dict | None:
    source = CARD_SOURCES.get(card_id)
    if not source:
        return None
    kind, restaurant = source
    if kind == "coop":
        week = coop_week()
        meals = week["restaurants"].get(restaurant, [])
        on = today().isoformat()
        return {"kind": "text", "source": "동국대학교 생활협동조합 주간 식단", "source_url": COOP_WEEK_URL,
                "restaurant": restaurant, "period": week["period"], "today": on,
                "today_meals": [m for m in meals if m["date"] == on], "week": meals}
    board = cached(kind, lambda: board_menu(kind))
    name = "남산학사 기숙사식당 주간 식단표" if kind == "dorm" else "경영관 D-Flex 식당 주간식단표"
    return {"kind": "image", "source": name, "source_url": board["post_url"], "title": board["title"],
            "period": f"{board['start']} ~ {board['end']}",
            "image_url": f"/menus/{card_id}/image" if board["image_source"] else None}


def menu_image(card_id: str) -> tuple[bytes, str] | None:
    kind, _ = CARD_SOURCES.get(card_id, (None, None))
    if kind not in ("dorm", "dflex"):
        return None
    source = cached(kind, lambda: board_menu(kind))["image_source"]
    if not source:
        return None
    content, _ = cached(f"{kind}-image:{source}", lambda: fetch_bytes(source))
    # 학교 서버가 이미지를 text/plain으로 보내므로 파일 앞부분으로 형식을 판단합니다.
    media_type = image_type(content)
    return (content, media_type) if media_type else None


def image_type(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None
