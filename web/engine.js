const buildings = campusData.buildings;
const buildingById = Object.fromEntries(buildings.map(b => [b.id, b]));
const facilities = buildings.flatMap(building => building.facilities.map(f => ({ ...f, building })));
const clean = value => value.toLowerCase().replace(/[\s()[\]·?!.,]/g, "");
const shortName = b => b.id === "main" ? "본관" : b.name;
const floorLabel = f => f.floor ? f.floor + (f.area === "outdoor" && f.floor !== "옥상" ? " 야외" : "") : "옥외";
const resetState = () => ({ current_building_id: null, destination_building_id: null, facility_id: null, pending_slot: null, candidate_ids: [] });

function findRoute(start, end, graph = campusGraph) {
  if (!graph.vertices.includes(start) || !graph.vertices.includes(end)) return { status: "unsupported" };
  if (start === end) return { status: "same_building", order: [start], edges: [], distance: null };
  const arcs = graph.edges.filter(e => e.verification === "verified" && e.from !== e.to &&
    graph.vertices.includes(e.from) && graph.vertices.includes(e.to) &&
    (e.distance_m === null || (Number.isFinite(e.distance_m) && e.distance_m >= 0))).flatMap(e => {
    const forward = { ...e, direction: "forward" };
    return e.bidirectional === true ? [forward, { ...e, from: e.to, to: e.from, direction: "reverse" }] : [forward];
  });
  function traverse(measuredOnly) {
    const queue = [{ at: start, last: null, order: [start], edges: [], cost: 0 }];
    const seen = new Set();
    while (queue.length) {
      if (measuredOnly) queue.sort((a, b) => a.cost - b.cost);
      const node = queue.shift();
      const key = JSON.stringify([node.at, node.last?.id, node.last?.direction]);
      if (seen.has(key)) continue;
      seen.add(key);
      if (node.at === end) return node;
      for (const arc of arcs) {
        if (arc.from !== node.at) continue;
        if (measuredOnly && !(Number.isFinite(arc.distance_m) && arc.distance_m >= 0)) continue;
        if (node.last && !graph.verified_transitions.some(t =>
          t.incoming_edge_id === node.last.id && t.incoming_direction === node.last.direction &&
          t.via_building_id === node.at && t.outgoing_edge_id === arc.id &&
          t.outgoing_direction === arc.direction)) continue;
        queue.push({ at: arc.to, last: arc, order: [...node.order, arc.to], edges: [...node.edges, arc], cost: node.cost + (arc.distance_m ?? 0) });
      }
    }
    return null;
  }
  const measured = traverse(true);
  const path = measured || traverse(false);
  return path ? { status: "verified", order: path.order, edges: path.edges, distance: measured?.cost ?? null } : { status: "unregistered" };
}

function findCampusRoute(start, end) {
  const route = findRoute(start, end);
  if (route.status !== "unregistered") return route;
  return findMappedWalk(buildingById[start]?.map_point, buildingById[end]?.map_point) || route;
}

const normalizeFloor = floor => /^(b\s*1|지하\s*1)/i.test(floor || "") ? "B1" : (floor || "").replace(/\s/g, "");
function buildingMentions(text) {
  const matches = buildings.flatMap(b => [b.name, ...b.aliases].flatMap(value => {
    const term = clean(value);
    const start = text.indexOf(term);
    return start < 0 ? [] : [{ b, start, end: start + term.length }];
  }));
  matches.sort((a, b) => a.start - b.start || b.end - a.end);
  let end = -1;
  const ids = new Set();
  return matches.filter(match => {
    if (match.start < end || ids.has(match.b.id)) return false;
    end = match.end;
    ids.add(match.b.id);
    return true;
  }).map(match => match.b);
}

function facilityMatches(query, scope, floor) {
  const text = clean(query);
  const terms = f => {
    const restroom = f.name.endsWith("화장실") ? ["화장실", f.name.replace("남자", "남성").replace("여자", "여성")] : [];
    return [f.name, ...f.aliases, ...f.services, ...restroom];
  };
  const ranked = facilities.filter(f => (!scope || f.building.id === scope) &&
    (!floor || normalizeFloor(f.floor) === floor)).map(f => ({
    f, score: Math.max(0, ...terms(f)
      .map(clean).filter(term => term.length > 1 ? text.includes(term) : text === term).map(term => term.length))
  }));
  const best = Math.max(0, ...ranked.map(row => row.score));
  return best ? ranked.filter(row => row.score === best).map(row => row.f) : [];
}

function resolveQuestion(query, previous = resetState()) {
  const state = { ...resetState(), ...previous };
  const input = clean(query);
  const answer = (message, matches = [], route = null, choices = []) => ({ message, matches, route, choices, state });
  if (/^(다시시작|초기화)$/.test(input)) {
    Object.assign(state, resetState());
    return answer("새로 시작했어요. 찾는 시설이나 건물을 입력해 주세요.");
  }
  const mentions = buildingMentions(input);
  const first = mentions[0]?.id;
  const isRoute = /길찾|가는길|가는법|가려면|어떻게가|이동|→|도착|출발|(?:에서|부터).+까지/.test(input);
  const closest = /가까운|가까이|최근접/.test(input);
  const candidates = choicesForQuestion => choicesForQuestion.map(b => ({ label: shortName(b), query: shortName(b) }));

  if (input.includes("남산홀") && !input.includes("본관") && (isRoute || input === "남산홀")) {
    return answer("본관 건물과 본관 3층 남산홀 중 어디를 찾으세요?", [], null, [
      { label: "본관 건물", query: isRoute ? "본관 어떻게 가?" : "본관" },
      { label: "본관 3층 남산홀", query: "본관 3층 남산홀" }
    ]);
  }

  if (state.pending_slot && first && mentions.length === 1 && !facilityMatches(query).length && !isRoute) {
    state[state.pending_slot] = first;
    state.pending_slot = null;
    state.candidate_ids = [];
    if (state.destination_building_id && state.current_building_id) return routeAnswer();
    if (state.destination_building_id) return askPlace("current_building_id");
  }
  if (isRoute) {
    const origin = input.match(/^(.+?)(?:에서|부터)(.+)$/);
    if (origin) {
      const originBuilding = buildingMentions(origin[1])[0]?.id || facilityMatches(origin[1])[0]?.building.id;
      const destinationBuilding = buildingMentions(origin[2])[0]?.id;
      if (originBuilding && destinationBuilding) {
        const destinations = facilityMatches(origin[2], destinationBuilding);
        state.current_building_id = originBuilding;
        state.destination_building_id = destinationBuilding;
        state.facility_id = destinations.length === 1 ? destinations[0].id : null;
        return routeAnswer();
      }
    }
    const matches = facilityMatches(query, mentions.length > 1 ? mentions[1].id : undefined);
    const correction = /(?:아니|말고).*출발|에서출발/.test(input) && mentions.length === 1;
    if (correction) {
      state.current_building_id = first;
    } else {
      state.facility_id = matches.length === 1 ? matches[0].id : null;
      const repeated = first && [buildingById[first].name, ...buildingById[first].aliases].some(name => input.split(clean(name)).length > 2);
      if (mentions.length > 1 || repeated) state.current_building_id = first;
      else if (first && (matches.length || /에서.+까지/.test(input))) state.current_building_id = first;
      state.destination_building_id = mentions[1]?.id || matches[0]?.building.id || (repeated ? first : null) ||
        (state.current_building_id === first && /에서/.test(input) ? null : first);
    }
    if (!state.destination_building_id) return askPlace("destination_building_id");
    if (!state.current_building_id) return askPlace("current_building_id");
    return routeAnswer();
  }
  const floorText = /(?:지하\s*1\s*층|b\s*1(?:\s*층)?|[1-9]\d*\s*층|옥상)/gi;
  const requestedFloors = [...query.matchAll(floorText)].filter(match =>
    !/^\s*(?:인데|에?\s*있(?:는데|어요|습니다)|에서\s*(?:출발|찾))/.test(query.slice(match.index + match[0].length)));
  const floor = normalizeFloor(requestedFloors.at(-1)?.[0]);
  const matches = facilityMatches(query, closest ? null : first, floor);
  if (matches.length) {
    if (closest && !first && !state.current_building_id) {
      state.facility_id = matches.length === 1 ? matches[0].id : null;
      return answer("출발 건물을 포함해서 다시 검색하거나, 아래 등록 시설 위치를 확인해 주세요.", matches, null,
        buildings.map(b => ({ label: shortName(b) + "에서 출발", query: shortName(b) + "에서 " + query })));
    }
    if (closest) {
      const start = first || state.current_building_id;
      const ranked = matches.map(f => ({ f, route: findCampusRoute(start, f.building.id) }));
      ranked.sort((a, b) => score(a.route) - score(b.route));
      const comparable = ranked.some(row => row.route.distance !== null && row.route.distance !== undefined);
      return answer(comparable ? "같은 건물의 시설을 먼저, 다른 건물은 계산된 보행 거리순으로 표시했어요." :
        "같은 건물의 시설을 우선 표시해요. 건물 간 거리를 비교할 수 있는 자료는 아직 없어요.", ranked.map(row => row.f));
    }
    const availability = /재고|운영|영업|지금.*가능|문열/.test(input);
    const only = matches.length === 1 ? matches[0] : null;
    return answer(availability ? "현재 운영시간과 재고는 확인되지 않아요. 등록된 위치를 확인해 주세요." :
      only ? shortName(only.building) + " " + floorLabel(only) + "에서 확인할 수 있어요." : "등록된 시설 " + matches.length + "곳을 찾았어요.", matches);
  }
  if (first && floor && /(?:(?:층|옥상)에?(?:뭐|무슨|시설)|(?:층|b1|옥상)$)/i.test(input)) {
    const rows = facilities.filter(f => f.building.id === first && normalizeFloor(f.floor) === floor);
    return answer(rows.length ? "층별 등록 시설이에요." : "해당 층에 등록된 시설을 찾지 못했어요.", rows);
  }
  if (first && [buildingById[first].name, ...buildingById[first].aliases].map(clean).includes(input)) {
    return { ...answer("건물 위치를 표시했어요."), building: first };
  }
  return answer(first ? "이 건물 자료에서 해당 시설을 확인할 수 없어요." : "등록된 시설을 찾지 못했어요. 시설 이름이나 건물명을 확인해 주세요.", [], null,
    first ? candidates([buildingById[first]]) : []);

  function askPlace(slot) {
    state.pending_slot = slot;
    state.candidate_ids = buildings.map(b => b.id);
    return answer(slot === "current_building_id" ? "지금 어느 건물에 계세요?" : "어느 건물로 가시나요?", [], null, candidates(buildings));
  }
  function routeAnswer() {
    state.pending_slot = null;
    state.candidate_ids = [];
    const f = facilities.find(row => row.id === state.facility_id && row.building.id === state.destination_building_id);
    return answer("", f ? [f] : [], { ...findCampusRoute(state.current_building_id, state.destination_building_id), start: state.current_building_id, end: state.destination_building_id });
  }
  function score(route) { return route.status === "same_building" ? -1 : route.distance ?? Infinity; }
}
