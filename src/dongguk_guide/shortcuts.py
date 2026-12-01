"""지름길 우선 길찾기.

길 그래프는 세 가지로 이뤄집니다.
1) data/shortcut_graph.json: 영상에서 확인한 건물·층 단위 지름길(엘리베이터, 구름다리, 연결통로 등)
2) data/campus_shortcuts.json: 3D 편집기로 직접 입력한 지점·연결(있을 때)
3) 바깥 길: 캠퍼스 장소끼리 직선거리로 이은 추정 길. 지형 고도로 오르막 비용을 더해,
   계단·언덕을 엘리베이터·구름다리로 피하는 지름길이 자연스럽게 먼저 골라지게 합니다.

가장 비용이 작은 경로에 지름길이 하나라도 들어 있으면 그 경로를 안내합니다.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import networkx as nx

DATA = Path(__file__).resolve().parents[2] / "data"
FLOOR_M = 3.6
WALK_SPEED = 1.2           # m/s
ELEVATOR_SECONDS = 45      # 기다림 포함
OUTDOOR_DETOUR = 1.3       # 직선거리 → 실제 걷는 거리 추정
CLIMB_COST = 10            # 오르막 1m를 평지 몇 m로 볼지
DESCENT_COST = 3
OUTDOOR_LINK_M = 450       # 이보다 먼 장소끼리는 바깥 길로 바로 잇지 않습니다(중간 장소를 거쳐 감)


def _read(name):
    path = DATA / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def metres(a, b):
    dy = (b[0] - a[0]) * 110540
    dx = (b[1] - a[1]) * 111320 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def floor_number(floor):
    if floor in (None, ""):
        return None
    text = str(floor).upper().replace("층", "").strip()
    if text.startswith("B"):
        return -int(text[1:] or 1)
    try:
        return int(text)
    except ValueError:
        return None


def floor_name(floor):
    n = floor_number(floor)
    return "" if n is None else (f"{n}층" if n > 0 else f"지하 {-n}층")


class Terrain:
    def __init__(self, grid):
        self.grid = grid

    def height(self, lat, lng):
        t = self.grid
        if not t:
            return 0.0
        fr = (lat - t["south"]) / (t["north"] - t["south"]) * (t["rows"] - 1)
        fc = (lng - t["west"]) / (t["east"] - t["west"]) * (t["cols"] - 1)
        fr, fc = min(max(fr, 0), t["rows"] - 1), min(max(fc, 0), t["cols"] - 1)
        r0, c0 = int(fr), int(fc)
        r1, c1 = min(r0 + 1, t["rows"] - 1), min(c0 + 1, t["cols"] - 1)
        u, v = fc - c0, fr - r0
        h = lambda r, c: t["heights"][r * t["cols"] + c]  # noqa: E731
        return h(r0, c0) * (1 - u) * (1 - v) + h(r0, c1) * u * (1 - v) + h(r1, c0) * (1 - u) * v + h(r1, c1) * u * v


def floor_offset(floor):
    """1층 바닥 기준 높이(m). 지하 1층은 -3.6m."""
    n = floor_number(floor)
    if n is None:
        return 0.0
    return (n - 1 if n > 0 else n) * FLOOR_M


def solve_least_squares(n, rows, prior):
    """작은 선형 최소제곱: Σ w(Σ a·x - c)^2 + Σ w(x - p)^2. 정규방정식을 가우스 소거로 풉니다."""
    matrix = [[0.0] * n for _ in range(n)]
    rhs = [0.0] * n
    for index, (value, weight) in prior.items():
        matrix[index][index] += weight
        rhs[index] += weight * value
    for terms, constant, weight in rows:
        for i, ai in terms:
            rhs[i] += weight * ai * constant
            for j, aj in terms:
                matrix[i][j] += weight * ai * aj
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(matrix[r][col]))
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        rhs[col], rhs[pivot] = rhs[pivot], rhs[col]
        if abs(matrix[col][col]) < 1e-12:
            continue
        for r in range(n):
            if r != col and matrix[r][col]:
                f = matrix[r][col] / matrix[col][col]
                for c in range(col, n):
                    matrix[r][c] -= f * matrix[col][c]
                rhs[r] -= f * rhs[col]
    return [rhs[i] / matrix[i][i] if matrix[i][i] else 0.0 for i in range(n)]


class ShortcutRouter:
    def __init__(self, pins, graph_data, editor_data=None, terrain=None, outlines=None):
        self.terrain = Terrain(terrain)
        self.outlines = outlines or {}
        self.sources = graph_data.get("sources", {})
        self.note = graph_data.get("note", "")
        self.graph = nx.DiGraph()
        self.nodes = {}
        pin_by_id = {p["id"]: p for p in pins if p.get("latitude") and p.get("longitude")}
        self.pin_names = {p["id"]: p["name"] for p in pins}

        def add_node(node_id, name, lat, lng, *, building_id=None, floor=None, ground=False, entrance=False):
            self.nodes[node_id] = {"id": node_id, "name": name, "lat": float(lat), "lng": float(lng),
                                   "building_id": building_id, "floor": floor, "ground": ground}
            self.graph.add_node(node_id)
            if entrance and building_id in pin_by_id:
                # 출입구 층은 바깥 길과 이어집니다. 건물에서 출발할 때는 어느 출입구로든 나갈 수 있고(G→출입구),
                # 건물에 도착할 때는 어느 출입구로든 들어오면 됩니다(출입구→A). 반대 방향은 두지 않아
                # "지하1층 출입구로 나갔다가 같은 건물 3층 출입구로 바로 들어가는" 순간이동을 막습니다.
                self.nodes[node_id]["ground"] = True
                # 건물 앞(1층 높이)에서 위층 출입구로 들어가려면 그만큼 계단을 오른다고 봅니다.
                rise = floor_offset(floor)
                self.graph.add_edge(f"G:{building_id}", node_id, weight=5 + (CLIMB_COST * rise if rise > 0 else DESCENT_COST * -rise),
                                    kind="enter", meters=0)
                self.graph.add_edge(node_id, f"A:{building_id}", weight=5, kind="arrive", meters=0)

        for pin in pin_by_id.values():
            add_node(f"G:{pin['id']}", pin["name"], pin["latitude"], pin["longitude"], building_id=pin["id"], ground=True)
            # 도착 전용 노드: 건물 앞(G) 또는 출입구 층에서 들어옵니다.
            self.nodes[f"A:{pin['id']}"] = {**self.nodes[f"G:{pin['id']}"], "id": f"A:{pin['id']}", "ground": False}
            self.graph.add_edge(f"G:{pin['id']}", f"A:{pin['id']}", weight=0, kind="arrive", meters=0)
        for place in graph_data.get("places", []):
            add_node(place["id"], place["name"], place["latitude"], place["longitude"], ground=True)
        for node in graph_data.get("nodes", []):
            pin = pin_by_id.get(node["building_id"])
            if pin:
                add_node(node["id"], node["name"], pin["latitude"], pin["longitude"], building_id=node["building_id"],
                         floor=node.get("floor"), entrance=node.get("entrance", False))

        def resolve(ref):
            return ref if ref in self.nodes else f"G:{ref}"

        self._solve_elevations(pin_by_id, graph_data, editor_data, resolve)

        for edge in graph_data.get("edges", []):
            self._add_shortcut(resolve(edge["from"]), resolve(edge["to"]), edge, reverse=False)
            if edge.get("bidirectional", True):
                self._add_shortcut(resolve(edge["to"]), resolve(edge["from"]), edge, reverse=True)

        # 3D 편집기 데이터
        if editor_data:
            for node in editor_data.get("nodes", []):
                node_id = f"E:{node['id']}"
                name = node.get("name") or f"{self.pin_names.get(node.get('building_id'), '')} {floor_name(node.get('floor'))}".strip()
                entrance = node.get("kind") in ("entrance", "outdoor") or floor_number(node.get("floor")) == 1
                add_node(node_id, name or node["id"], node["latitude"], node["longitude"], building_id=node.get("building_id"),
                         floor=node.get("floor"), ground=not node.get("building_id"), entrance=entrance)
                self.nodes[node_id]["elev"] = float(node.get("elevation_m") or 0)
            for edge in editor_data.get("edges", []):
                item = {"id": f"E:{edge['id']}", "kind": edge["kind"], "meters": edge["distance_m"],
                        "text": edge.get("note") or "", "sources": [edge.get("evidence") or "3D 편집기 입력"],
                        "flat": edge["kind"] in ("bridge", "indoor", "elevator")}
                self._add_shortcut(f"E:{edge['source']}", f"E:{edge['target']}", item, reverse=False)
                if edge.get("bidirectional", True):
                    self._add_shortcut(f"E:{edge['target']}", f"E:{edge['source']}", item, reverse=True)

        # 바깥 길(추정): 지상 장소끼리
        ground = [n for n in self.nodes.values() if n["ground"]]
        for a in ground:
            for b in ground:
                if a is b or (a["building_id"] and a["building_id"] == b["building_id"]):
                    continue  # 같은 건물의 출입구끼리는 바깥 길로 바로 잇지 않습니다(층이 다름).
                if self.graph.has_edge(a["id"], b["id"]):
                    continue  # 영상에서 확인한 지름길이 이미 있으면 추정 바깥 길로 덮어쓰지 않습니다.
                d = metres((a["lat"], a["lng"]), (b["lat"], b["lng"]))
                if d > OUTDOOR_LINK_M:
                    continue
                climb = b["elev"] - a["elev"]
                walk = d * OUTDOOR_DETOUR
                cost = walk + (CLIMB_COST * climb if climb > 0 else DESCENT_COST * -climb)
                self.graph.add_edge(a["id"], b["id"], weight=cost, kind="outdoor", meters=walk, climb=climb)

    def _solve_elevations(self, pin_by_id, graph_data, editor_data, resolve):
        """건물마다 1층 바닥 해발을 추정해 모든 노드에 높이(elev)를 붙입니다.

        지형 격자(약 30m 간격)는 경사지의 층 높이차를 뭉개므로, 영상에서 확인한 "같은 높이" 관계
        (예: 사회과학관 3층 = 혜화관 1층, 혜화관 4층 = 법학관 1층, 본관 3층 = 팔정도)를 강한 조건으로,
        지형 고도를 약한 기준으로 두고 최소제곱으로 맞춥니다. 3D 편집기의 층 설정이 있으면 그 값을 따릅니다.
        """
        index = {}
        prior = {}
        for pin_id, pin in pin_by_id.items():
            index[pin_id] = len(index)
            outline = self.outlines.get(pin_id)
            ground = (min(self.terrain.height(lat, lng) for lat, lng in outline) if outline
                      else self.terrain.height(float(pin["latitude"]), float(pin["longitude"])))
            prior[index[pin_id]] = (ground, 0.3)
        for place in graph_data.get("places", []):
            index[place["id"]] = len(index)
            prior[index[place["id"]]] = (self.terrain.height(place["latitude"], place["longitude"]), 0.3)
        for setting in (editor_data or {}).get("buildings", []):
            if setting["building_id"] in index:
                prior[index[setting["building_id"]]] = (setting["ground_elevation_m"], 50.0)

        def variable(node_id):
            node = self.nodes.get(node_id)
            if not node:
                return None
            if node_id in index:
                return index[node_id], 0.0
            if node.get("building_id") in index:
                return index[node["building_id"]], floor_offset(node.get("floor"))
            return None

        rows = []
        for edge in graph_data.get("edges", []):
            if not (edge["kind"] in ("bridge", "indoor") or (edge["kind"] == "walk" and edge.get("flat"))):
                continue
            a, b = variable(resolve(edge["from"])), variable(resolve(edge["to"]))
            if a and b and a[0] != b[0]:
                rows.append(([(a[0], 1.0), (b[0], -1.0)], b[1] - a[1], 20.0))  # 영상 사실은 지형보다 훨씬 강하게
        values = solve_least_squares(len(index), rows, prior)
        self.base_elevation = {key: round(values[i], 1) for key, i in index.items()}
        for node_id, node in self.nodes.items():
            found = variable(node_id)
            node["elev"] = values[found[0]] + found[1] if found else self.terrain.height(node["lat"], node["lng"])

    def _add_shortcut(self, a, b, edge, reverse):
        if a not in self.nodes or b not in self.nodes:
            return
        na, nb = self.nodes[a], self.nodes[b]
        d = edge.get("meters") or metres((na["lat"], na["lng"]), (nb["lat"], nb["lng"]))
        kind = edge["kind"]
        floors = abs((floor_number(na["floor"]) or 1) - (floor_number(nb["floor"]) or 1))
        if kind == "elevator":
            meters, cost = 0.0, 25 + 3 * floors
        elif kind == "stairs":
            meters, cost = max(d, 10), max(d, 10) * 1.2 + 12 * floors + 10
        elif kind in ("indoor", "bridge"):
            meters, cost = max(d, 15), max(d, 15)
        else:
            meters = d * (1.1 if edge.get("flat") else OUTDOOR_DETOUR)
            climb = nb["elev"] - na["elev"]
            # 영상에서 평지로 확인된 길(flat)은 지형 격자의 고도차를 비용에 넣지 않습니다.
            cost = meters if edge.get("flat") else meters + (CLIMB_COST * climb if climb > 0 else DESCENT_COST * -climb)
        text = edge.get("text_reverse") if reverse and edge.get("text_reverse") else None
        self.graph.add_edge(a, b, weight=cost, kind=kind, meters=meters, shortcut=True, edge_id=edge["id"],
                            text=text, forward_text=None if reverse else edge.get("text"), reverse=reverse,
                            sources=edge.get("sources", []), confidence=edge.get("confidence", "normal"))

    # ── 경로 ──
    def _attach(self, graph, nodes, point, node_id):
        """건물 핀이면 그 지상 노드를 쓰고, 아니면(시설 카드 등) 임시 노드를 만들어 근처 지상 장소와 잇습니다."""
        if point.get("id") and f"G:{point['id']}" in nodes:
            return f"G:{point['id']}"
        lat, lng = float(point["latitude"]), float(point["longitude"])
        # 이미 아는 장소(팔정도 등) 바로 옆이면 그 장소를 그대로 씁니다.
        near = min((n for n in nodes.values() if n["ground"]), key=lambda n: metres((lat, lng), (n["lat"], n["lng"])))
        if metres((lat, lng), (near["lat"], near["lng"])) <= 20:
            return near["id"]
        nodes[node_id] = {"id": node_id, "name": point.get("name", ""), "lat": lat, "lng": lng,
                          "building_id": None, "floor": None, "ground": True, "elev": self.terrain.height(lat, lng)}
        for other in [n for n in nodes.values() if n["ground"] and n["id"] != node_id]:
            d = metres((lat, lng), (other["lat"], other["lng"]))
            if d <= OUTDOOR_LINK_M:
                walk = d * OUTDOOR_DETOUR
                for x, y in ((nodes[node_id], other), (other, nodes[node_id])):
                    climb = y["elev"] - x["elev"]
                    cost = walk + (CLIMB_COST * climb if climb > 0 else DESCENT_COST * -climb)
                    graph.add_edge(x["id"], y["id"], weight=cost, kind="outdoor", meters=walk, climb=climb)
        return node_id

    def route(self, origin, destination):
        """지름길이 들어간 최소 비용 경로. 가장 싼 경로가 바깥 길뿐이면 None(카카오 도보 경로를 쓰면 됨)."""
        graph, nodes = self.graph.copy(), dict(self.nodes)
        start = self._attach(graph, nodes, origin, "T:start")
        end = self._attach(graph, nodes, destination, "T:end")
        if end.startswith("G:"):
            end = "A:" + end[2:]
        if start == end:
            return None
        try:
            path = nx.shortest_path(graph, start, end, weight="weight")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None
        legs = [(a, b, graph.edges[a, b]) for a, b in zip(path, path[1:])]
        # 엘리베이터·구름다리·연결통로·계단 같은 실내/층 이동 지름길이 하나도 없으면 바깥 길뿐이므로 카카오 도보 경로에 맡깁니다.
        if not any(data.get("shortcut") and data["kind"] != "walk" for _, _, data in legs):
            return None
        return self._describe(nodes, path, legs)

    def _describe(self, nodes, path, legs):
        steps, meters, seconds, used_sources = [], 0.0, 0.0, []
        for a, b, data in legs:
            na, nb = nodes[a], nodes[b]
            kind = data["kind"]
            if kind in ("enter", "arrive"):
                continue
            meters += data["meters"]
            seconds += ELEVATOR_SECONDS if kind == "elevator" else data["meters"] / WALK_SPEED
            if kind == "outdoor":
                climb = data.get("climb", 0)
                slope = f" (오르막 약 {round(climb)}m)" if climb >= 4 else ""
                text = f"{self._place(na)}에서 {self._place(nb)}까지 바깥 길로 약 {max(10, round(data['meters'] / 10) * 10)}m 걸어갑니다{slope}."
            else:
                # 영상과 같은 방향이면 영상 설명, 반대 방향이면 반대 방향 설명(없으면 층 정보로 만든 문장)
                text = (data.get("text") if data.get("reverse") else data.get("forward_text")) or self._template(kind, na, nb)
            if data.get("confidence") == "low":
                text += " (영상에서 일부만 확인된 구간입니다)"
            steps.append({"text": text, "kind": kind, "from": self._place(na), "to": self._place(nb),
                          "from_floor": na["floor"], "to_floor": nb["floor"], "shortcut": bool(data.get("shortcut")),
                          "from_building": self.pin_names.get(na.get("building_id"), ""),
                          "to_building": self.pin_names.get(nb.get("building_id"), ""),
                          "from_point": [na["lng"], na["lat"]], "to_point": [nb["lng"], nb["lat"]],
                          "meters": round(data["meters"]),
                          "sources": data.get("sources", [])})
            used_sources += [s.split()[0] for s in data.get("sources", []) if s]
        points = [[nodes[n]["lng"], nodes[n]["lat"]] for n in path]
        compact = [points[0]] + [p for prev, p in zip(points, points[1:]) if p != prev]
        return {
            "distance_m": round(meters),
            "minutes": max(1, round(seconds / 60)),
            "steps": steps,
            "path": compact,
            "floor_changes": sum(1 for s in steps if s["kind"] in ("elevator", "stairs", "bridge")),
            "sources": [{"id": key, **self.sources[key]} for key in dict.fromkeys(used_sources) if key in self.sources],
            "note": self.note,
        }

    def _place(self, node):
        if node["floor"] is not None:
            return node["name"]
        return node["name"] or self.pin_names.get(node.get("building_id"), "")

    @staticmethod
    def _template(kind, a, b):
        if kind == "elevator":
            up = (floor_number(b["floor"]) or 0) > (floor_number(a["floor"]) or 0)
            return f"엘리베이터를 타고 {floor_name(a['floor'])}에서 {floor_name(b['floor'])}으로 {'올라' if up else '내려'}갑니다."
        if kind == "stairs":
            return f"계단으로 {a['name']}에서 {b['name']}(으)로 갑니다."
        if kind == "bridge":
            return f"구름다리·연결 통로를 건너 {a['name']}에서 {b['name']}(으)로 갑니다."
        if kind == "indoor":
            return f"건물 안 통로로 {a['name']}에서 {b['name']}(으)로 갑니다."
        return f"{a['name']}에서 {b['name']}까지 걸어갑니다."


@lru_cache(maxsize=1)
def _cached_router(editor_mtime):
    snapshot = _read("campus_map_snapshot.json")
    osm = _read("campus_osm_editor.json") or {}
    names = {p["name"]: p["id"] for p in snapshot["buildings"]}
    outlines = {}
    for building in osm.get("buildings", []):
        for name in building.get("campus_names", []):
            if name in names and not building.get("part"):
                outlines.setdefault(names[name], building["outline"])
    return ShortcutRouter(snapshot["buildings"], _read("shortcut_graph.json") or {},
                          _read("campus_shortcuts.json"), osm.get("terrain"), outlines)


def router():
    """3D 편집기에서 지름길을 저장하면 다음 조회부터 새 그래프를 씁니다."""
    editor = DATA / "campus_shortcuts.json"
    return _cached_router(editor.stat().st_mtime if editor.exists() else 0)
