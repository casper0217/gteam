function walkingDistance(a, b) {
  const north = (b[1] - a[1]) * 111195;
  const east = (b[0] - a[0]) * 111195 * Math.cos((a[1] + b[1]) * Math.PI / 360);
  return Math.hypot(north, east);
}

function snapToWalkway(point, network) {
  let best = null;
  const xScale = Math.cos(point[1] * Math.PI / 180);
  network.segments.forEach(([from, to], segment) => {
    const a = network.points[from], b = network.points[to];
    const dx = (b[0] - a[0]) * xScale, dy = b[1] - a[1];
    const lengthSquared = dx * dx + dy * dy;
    if (!lengthSquared) return;
    const position = ((point[0] - a[0]) * xScale * dx + (point[1] - a[1]) * dy) / lengthSquared;
    const t = Math.min(1, Math.max(0, position));
    const snapped = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
    const offset = walkingDistance(point, snapped);
    if (!best || offset < best.offset) best = { segment, t, point: snapped, offset };
  });
  return best?.offset <= 90 ? best : null;
}

function findMappedWalk(start, end, network = walkingNetwork) {
  if (!start || !end) return null;
  const origin = snapToWalkway([start[1], start[0]], network);
  const destination = snapToWalkway([end[1], end[0]], network);
  if (!origin || !destination) return null;
  const source = network.points.length, target = source + 1;
  const points = [...network.points, origin.point, destination.point];
  const adjacency = points.map(() => []);
  function add(from, to, kind) {
    const distance = walkingDistance(points[from], points[to]);
    const cost = distance * (kind === "road" ? 1.15 : 1);
    adjacency[from].push({ to, distance, cost, kind });
  }
  network.segments.forEach(([from, to, bidirectional, kind], index) => {
    add(from, to, kind);
    if (bidirectional) add(to, from, kind);
    if (index === origin.segment) {
      add(source, to, kind);
      if (bidirectional || origin.t === 0) add(source, from, kind);
    }
    if (index === destination.segment) {
      add(from, target, kind);
      if (bidirectional || destination.t === 1) add(to, target, kind);
    }
    if (index === origin.segment && index === destination.segment && (bidirectional || origin.t <= destination.t)) {
      add(source, target, kind);
    }
  });

  const pending = [{ at: source, cost: 0 }];
  const costs = points.map(() => Infinity);
  const previous = [];
  costs[source] = 0;
  while (pending.length) {
    pending.sort((a, b) => b.cost - a.cost);
    const { at, cost } = pending.pop();
    if (at === target) break;
    if (cost > costs[at]) continue;
    for (const arc of adjacency[at]) {
      const nextCost = cost + arc.cost;
      if (nextCost >= costs[arc.to]) continue;
      costs[arc.to] = nextCost;
      previous[arc.to] = { from: at, arc };
      pending.push({ at: arc.to, cost: nextCost });
    }
  }
  if (!previous[target]) return null;
  const coordinates = [points[target]];
  let distance = 0, hasSteps = false;
  for (let at = target; at !== source;) {
    const { from, arc } = previous[at];
    distance += arc.distance;
    hasSteps ||= arc.kind === "steps" && arc.distance > 1;
    if (arc.distance) coordinates.push(points[from]);
    at = from;
  }
  return {
    status: distance < 1 ? "shared_walkway" : "mapped_walk",
    distance: Math.round(distance),
    hasSteps,
    edges: coordinates.length > 1 ? [{ geometry: { type: "LineString", coordinates: coordinates.reverse() } }] : [],
  };
}
