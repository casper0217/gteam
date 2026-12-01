const paths = {
  compass:'<circle cx="12" cy="12" r="9"/><path d="m15.5 8.5-2 5-5 2 2-5z"/>',
  external:'<path d="M13 5h6v6m0-6-9 9M18 13v5a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  search:'<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4 4"/>',
  route:'<circle cx="6" cy="18" r="2"/><circle cx="18" cy="6" r="2"/><path d="M8 18h7a3 3 0 1 0 0-6H9a3 3 0 1 1 0-6h7"/>',
  building:'<path d="M4 21h16M6 21V5l12-2v18M10 8h1m3 0h1m-5 4h1m3 0h1m-5 4h1m3 0h1"/>',
  map:'<path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3zm6-3v15m6-12v15"/>',
  target:'<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/>',
  print:'<path d="M7 8V3h10v5m-10 9H4V8h16v9h-3M7 14h10v7H7zM16 11h1"/>',
  umbrella:'<path d="M3 13a9 9 0 1 1 18 0H3zm9 0v6a2 2 0 0 0 4 0"/>',
  restroom:'<circle cx="12" cy="5" r="2"/><path d="M12 9v6m-4-3 4-3 4 3m-7 9 3-6 3 6"/>',
  bolt:'<path d="m13 2-8 12h6l-1 8 9-12h-6z"/>',
  arrow:'<path d="M4 12h15m-6-6 6 6-6 6"/>'
};
const icon = name => '<svg viewBox="0 0 24 24" aria-hidden="true">' + paths[name] + '</svg>';
const content = document.querySelector("#content");
const mapLayer = document.querySelector("#map-layer");
let state = resetState(), mode = "search", active = new Set(), selectedBuilding = null;
let searchTerm = "", response = null, zoom = 1, map = null, markers = null, routeLayer = null;
let buildingFilter = "";
let routeInput = { start: "", end: "", facility: "" }, routeResult = null;
const quick = [["프린트", "print"], ["우산 대여", "umbrella"], ["화장실", "restroom"], ["휴대폰 충전", "bolt"]];
const escapeHTML = value => String(value).replace(/[&<>"']/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" })[c]);

function draw(focus = false) {
  document.querySelectorAll("[data-mode]").forEach(button => button.setAttribute("aria-pressed", button.dataset.mode === mode));
  content.innerHTML = mode === "search" ? searchView() : mode === "route" ? routeView() : buildingsView();
  document.querySelectorAll("[data-icon]:empty").forEach(el => { el.innerHTML = icon(el.dataset.icon); });
  drawMap();
  if (focus) content.querySelector("[data-focus]")?.focus();
}
function searchView() {
  return '<p class="eyebrow">무엇을 찾으세요?</p><h2>캠퍼스 시설 검색</h2><p class="muted">평소에 쓰는 말로 시설과 서비스를 검색해 보세요.</p>' +
    '<form class="query" id="ask-form">' + icon("search") + '<input name="query" data-focus aria-label="시설이나 건물 검색" placeholder="예: 명진관에서 출력 어디서 해?" maxlength="180" required value="' +
    escapeHTML(searchTerm) + '"><button class="primary">검색</button></form>' +
    '<section class="quick"><h3>자주 찾는 서비스</h3><div class="chips">' + quick.map(([label, symbol]) =>
      '<button class="chip" data-query="' + label + '">' + icon(symbol) + label + '</button>').join("") + '</div></section>' +
    (response ? '<div class="result-head"><h3>검색 결과</h3><button class="linklike" data-action="clear">다시 시작</button></div><div aria-live="polite">' +
      (response.message ? '<p class="feedback">' + response.message + '</p>' : "") +
      choicesView(response.choices) + (response.route ? renderRoute(response.route) : "") +
      response.matches.map(facilityCard).join("") + (response.building ? buildingSections(buildingById[response.building]) : "") + '</div>' :
      '<div class="example"><b>이렇게 물어보세요</b><button data-query="본관에서 우산 어디서 빌려?">본관에서 우산 어디서 빌려?</button></div>');
}
function choicesView(choices) {
  if (choices.length > 8) {
    return '<form class="route-form choice-form" id="choice-form"><label>건물 선택<select name="query" required>' +
      '<option value="">건물을 선택하세요</option>' + choices.map(c => '<option value="' + escapeHTML(c.query) +
        '">' + escapeHTML(c.label) + '</option>').join("") +
      '</select></label><button class="small-btn">선택</button></form>';
  }
  return choices.length ? '<div class="chips">' + choices.map(c =>
    '<button class="chip" data-query="' + escapeHTML(c.query) + '">' + escapeHTML(c.label) + '</button>').join("") + '</div>' : "";
}
function facilityCard(f) {
  return '<article class="result"><small>' + shortName(f.building) + ' · ' + floorLabel(f) + '</small><strong>' + f.name + '</strong>' +
    (f.location_detail ? '<p class="muted">' + escapeHTML(f.location_detail) + '</p>' : "") +
    (f.services.length ? '<p class="muted">' + f.services.join(" · ") + '</p>' : "") +
    '<button class="small-btn" data-facility="' + f.id + '">' + icon("route") + '이곳으로 길찾기</button>' +
    '<details><summary>시설 정보 출처</summary>' + f.source_refs.map(id => {
      const s = campusData.sources[id];
      return '<a href="' + escapeHTML(s.url) + '" target="_blank" rel="noopener">' + escapeHTML(s.title) + ' · ' + escapeHTML(s.section) + '</a><br>';
    }).join("") + '</details></article>';
}
function buildingsView() {
  return '<p class="eyebrow">서울캠퍼스</p><h2>건물 목록</h2><p class="muted">서울캠퍼스 건물 ' + buildings.length +
    '곳의 위치를 확인하세요.</p><label class="building-filter">건물 검색<input type="search" id="building-filter" placeholder="예: 경영관 또는 사과관" value="' +
    escapeHTML(buildingFilter) + '"></label><div id="building-results">' + buildingRows() + '</div>';
}
function buildingRows() {
  const query = clean(buildingFilter);
  const shown = buildings.filter(b => !query || [b.name, ...b.aliases].some(name => clean(name).includes(query)));
  return shown.map(b => '<button class="building-row" data-building="' + b.id + '" aria-expanded="' + (selectedBuilding === b.id) +
    '"><span class="number">' + b.map_no + '</span><span><strong>' + escapeHTML(b.name) + '</strong><small>' +
    (b.facilities.length ? '등록 시설 ' + b.facilities.length + '곳' : '층별 자료 미등록') +
    '</small></span><span class="arrow">' + icon("arrow") + '</span></button>' +
    (selectedBuilding === b.id ? buildingSections(b) : "")).join("") ||
    '<p class="feedback">해당 이름의 건물을 찾지 못했어요.</p>';
}
function buildingSections(b) {
  const groups = Map.groupBy(b.facilities, f => f.floor ?? "옥외");
  const floors = [...groups].map(([floor, list]) => '<details class="floor" open><summary>' + floor + '</summary><ul>' +
    list.map(f => '<li>' + f.name + (f.floor && f.floor !== "옥상" && f.area === "outdoor" ? " <small>· 야외</small>" : "") +
      (f.services.length ? '<p class="muted">' + f.services.join(" · ") + '</p>' : "") + '</li>').join("") + '</ul></details>').join("") +
    '<button class="small-btn" data-destination="' + b.id + '">이 건물로 길찾기</button>';
  return groups.size ? floors : '<p class="feedback">공식 카드에 층별 시설 안내가 없어요.</p>' + floors;
}
function routeView() {
  const options = value => '<option value="">건물 선택</option>' + buildings.map(b => '<option value="' + b.id +
    '"' + (value === b.id ? " selected" : "") + '>' + b.name + '</option>').join("");
  const f = facilities.find(row => row.id === routeInput.facility);
  return '<p class="eyebrow">건물 간 이동</p><h2>길찾기</h2><p class="muted">출발 건물과 도착 건물을 선택하세요.</p>' +
    '<form class="route-form" id="route-form"><label>출발 건물<select name="start" data-focus required>' + options(routeInput.start) +
    '</select></label><label>도착 건물<select name="end" required>' + options(routeInput.end) + '</select></label>' +
    (f ? '<p class="muted">도착 시설 · ' + f.name + ' · ' + floorLabel(f) + '</p>' : "") +
    '<div class="route-actions"><button type="button" class="small-btn" data-action="swap">출발·도착 바꾸기</button><button class="primary">경로 확인</button></div></form>' +
    (routeResult ? '<div aria-live="polite">' + renderRoute(routeResult) + (f ? facilityCard(f) : "") + '</div>' : "");
}
function renderRoute(route) {
  const names = (route.order || [route.start, route.end]).map(id => shortName(buildingById[id]));
  if (route.status === "same_building") return '<div class="feedback"><strong>같은 건물 · ' + names[0] + '</strong><br>도착 시설이나 층별 시설을 확인해 주세요.<br><button class="linklike" data-building="' + route.end + '">층별 시설 보기</button></div>';
  if (route.status === "verified") return '<div class="feedback"><strong>' + names.join(" → ") + '</strong><br>' +
    (route.distance === null ? "거리 미등록" : "거리 확인 구간 기준 · " + route.distance + "m") + '</div>';
  if (route.status === "mapped_walk" || route.status === "shared_walkway") {
    const summary = route.status === "shared_walkway" ? "같은 보행로 지점 이용" :
      "약 " + route.distance.toLocaleString("ko-KR") + "m · 도보 약 " + Math.max(1, Math.ceil(route.distance / 70)) + "분";
    return '<div class="feedback walking-result"><strong>' + names.map(escapeHTML).join(" → ") + '</strong>' +
      '<p>' + summary + '</p><small>건물 주변 보행로 기준' + (route.hasSteps ? ' · 계단 구간 포함' : '') +
      ' · © <a href="' + walkingNetwork.source_url + '" target="_blank" rel="noopener">OpenStreetMap 기여자</a></small></div>';
  }
  return '<div class="feedback"><strong>' + names.map(escapeHTML).join(" → ") +
    '</strong><br>지도 데이터에서 두 건물 사이의 보행로를 연결하지 못했어요.<br><a class="linklike" href="' +
    officialMap + '" target="_blank" rel="noopener">공식 캠퍼스맵에서 확인</a></div>';
}
function pin(b, fallback = false) {
  const highlighted = active.has(b.id);
  return '<button class="pin' + (highlighted ? ' active' : '') + (highlighted && active.size <= 2 ? ' named' : '') + '" data-building="' + b.id +
    '" title="' + escapeHTML(b.name) + '" aria-label="' + escapeHTML(b.name) + ' 층별 시설 보기" ' +
    (fallback ? 'style="left:' + fallback.x + '%;top:' + fallback.y + '%"' : '') +
    '><b>' + b.map_no + '</b><span>' + escapeHTML(shortName(b)) + '</span></button>';
}
const camera = [37.55820, 126.99973];
const points = buildings.filter(b => b.map_point).map(b => b.map_point);
const lats = points.map(p => p[0]), lons = points.map(p => p[1]);
const ratio = (value, values) => (value - Math.min(...values)) / (Math.max(...values) - Math.min(...values) || 1);
const fallbackPoint = ([lat, lon]) => ({
  x: 10 + 80 * ratio(lon, lons),
  y: 12 + 76 * (1 - ratio(lat, lats)),
});
function fitCampus() {
  if (points.length > 1) map.fitBounds(points, { padding: [28, 30], maxZoom: 18 });
  else map.setView(points[0] || camera, 18);
}
function visibleRoute() {
  return mode === "route" ? routeResult : mode === "search" ? response?.route : null;
}
function drawMap() {
  const route = visibleRoute();
  if (!map) {
    const lines = (route?.edges || []).filter(edge => edge.geometry?.type === "LineString").map(edge => {
      const points = edge.geometry.coordinates.map(([lon, lat]) => {
        const { x, y } = fallbackPoint([lat, lon]);
        return x.toFixed(3) + "," + y.toFixed(3);
      }).join(" ");
      return '<polyline vector-effect="non-scaling-stroke" points="' + points + '"></polyline>';
    }).join("");
    const sketch = lines ? '<svg class="walk-sketch" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">' + lines + '</svg>' : "";
    mapLayer.innerHTML = sketch + buildings.filter(b => b.map_point).map(b => pin(b, fallbackPoint(b.map_point))).join("") +
      '<span class="map-notice">건물 위치 안내</span>';
    mapLayer.style.setProperty("--zoom", zoom);
    return;
  }
  markers.clearLayers();
  routeLayer.clearLayers();
  buildings.forEach(b => {
    if (!b.map_point) return;
    const marker = L.marker(b.map_point, {
      icon: L.divIcon({ className: "pin-shell", html: pin(b), iconSize: [0, 0] }),
      keyboard: false,
      zIndexOffset: active.has(b.id) ? 500 : 0,
    }).addTo(markers);
    marker.getElement().querySelector("button").addEventListener("click", selectFromMap);
  });
  route?.edges?.forEach(edge => {
    if (edge.geometry?.type === "LineString") L.geoJSON(edge.geometry, { style: { color: "#bc451f", weight: 5 } }).addTo(routeLayer);
  });
  if (route?.status === "mapped_walk" && route.edges.length) {
    const coordinates = route.edges[0].geometry.coordinates;
    const markers = [[coordinates[0], "보행로 시작"], [coordinates.at(-1), "보행로 도착"]];
    for (const [[lon, lat], label] of markers) {
      L.circleMarker([lat, lon], { radius: 5, color: "#bc451f", fillColor: "#fff", fillOpacity: 1, weight: 3 })
        .bindTooltip(label).addTo(routeLayer);
    }
    map.fitBounds([
      ...coordinates.map(([lon, lat]) => [lat, lon]),
      buildingById[route.start].map_point, buildingById[route.end].map_point,
    ], { padding: [45, 42], maxZoom: 19 });
  }
}
function initMap() {
  if (!window.L) return;
  mapLayer.innerHTML = "";
  mapLayer.classList.add("leaflet-ready");
  map = L.map(mapLayer, { zoomControl:false, minZoom:15, maxZoom:20, scrollWheelZoom:false });
  fitCampus();
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxNativeZoom:19, maxZoom:20,
    attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' }).addTo(map);
  markers = L.layerGroup().addTo(map);
  routeLayer = L.layerGroup().addTo(map);
  drawMap();
}
function selectFromMap(event) {
  setBuilding(event.currentTarget.dataset.building);
}
function setBuilding(id) {
  selectedBuilding = id;
  const b = buildingById[id];
  const query = clean(buildingFilter);
  if (query && ![b.name, ...b.aliases].some(name => clean(name).includes(query))) buildingFilter = "";
  active = new Set([id]);
  mode = "buildings";
  draw();
  if (map && b.map_point) map.panInside(b.map_point, { padding: [30, 30] });
  content.querySelector(".building-row[data-building=" + id + "]")?.focus();
}
function ask(query) {
  if (!query.trim()) return;
  searchTerm = query;
  response = resolveQuestion(query, state);
  state = response.state;
  active = new Set([response.building, response.route?.start, response.route?.end, ...response.matches.map(f => f.building.id)].filter(Boolean));
  draw(true);
}
document.addEventListener("submit", event => {
  if (!["ask-form", "choice-form", "route-form"].includes(event.target.id)) return;
  event.preventDefault();
  const values = new FormData(event.target);
  if (event.target.id !== "route-form") return ask(values.get("query"));
  const start = values.get("start"), end = values.get("end");
  routeResult = { ...findCampusRoute(start, end), start, end };
  active = new Set([start, end]);
  draw(true);
});
document.addEventListener("input", event => {
  if (event.target.id !== "building-filter") return;
  buildingFilter = event.target.value;
  content.querySelector("#building-results").innerHTML = buildingRows();
});
document.addEventListener("change", event => {
  if (event.target.form?.id !== "route-form") return;
  routeInput[event.target.name] = event.target.value;
  if (event.target.name === "end") routeInput.facility = "";
  routeResult = null;
  active = new Set([routeInput.start, routeInput.end].filter(Boolean));
  const name = event.target.name;
  draw();
  content.querySelector("select[name=" + name + "]")?.focus();
});
document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  const { mode: next, query, building, facility, destination, action } = button.dataset;
  if (next) {
    mode = next;
    active = new Set((mode === "route" ? [routeInput.start, routeInput.end] :
      mode === "buildings" ? [selectedBuilding] : [response?.building, response?.route?.start, response?.route?.end,
        ...(response?.matches.map(f => f.building.id) || [])]).filter(Boolean));
    return draw();
  }
  if (query) return ask(query);
  if (building) {
    if (button.classList.contains("building-row") && selectedBuilding === building) {
      selectedBuilding = null;
      active.clear();
      draw();
      content.querySelector(".building-row[data-building=" + building + "]")?.focus();
      return;
    }
    return setBuilding(building);
  }
  if (facility || destination) {
    const f = facilities.find(row => row.id === facility);
    routeInput = { start: state.current_building_id || routeInput.start, end: f?.building.id || destination, facility: f?.id || "" };
    active = new Set([routeInput.start, routeInput.end].filter(Boolean));
    routeResult = null;
    mode = "route";
    return draw(true);
  }
  if (action === "clear") {
    state = resetState();
    searchTerm = "";
    response = null;
    active.clear();
    return draw(true);
  }
  if (action === "swap") {
    routeInput = { start: routeInput.end, end: routeInput.start, facility: "" };
    routeResult = null;
    active = new Set([routeInput.start, routeInput.end].filter(Boolean));
    draw();
    content.querySelector('[data-action="swap"]').focus();
  }
  if (action?.startsWith("zoom-")) {
    if (map) {
      if (action === "zoom-reset") fitCampus();
      else map.setZoom(map.getZoom() + (action === "zoom-in" ? 1 : -1));
    } else {
      zoom = action === "zoom-reset" ? 1 : Math.max(0.85, Math.min(1.5, zoom + (action === "zoom-in" ? .15 : -.15)));
      mapLayer.style.setProperty("--zoom", zoom);
    }
  }
});
draw();
const leaflet = document.createElement("script");
leaflet.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
leaflet.integrity = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=";
leaflet.crossOrigin = "anonymous";
leaflet.onload = initMap;
document.head.append(leaflet);
