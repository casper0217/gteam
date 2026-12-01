const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.join(__dirname, "..");
const output = process.argv[2] || path.join(root, "web-dist");
const read = file => fs.readFileSync(file, "utf8");
const fixture = JSON.parse(read(path.join(__dirname, "fixtures", "campus_graph_directional.json")));
const sources = ["data.js", "walking.js", "engine.js"].map(file => read(path.join(output, file)));

vm.runInNewContext(sources.join("\n") + "\n" + String.raw`
assert.equal(facilities.length, expectedFacilities);
assert.equal(campusData.data_version, campusGraph.data_version);
assert.ok(buildings.every(b => b.map_point?.every(Number.isFinite)));
assert.equal(buildings.length, 31);
assert.equal(resolveQuestion("사과관").building, "campus-b32");
assert.equal(resolveQuestion("중도").building, "campus-b46");
assert.equal(resolveQuestion("정각원").building, "campus-b21");
assert.equal(resolveQuestion("사회과학관 2층 출력").matches.map(f => f.building.name).join(","), "사회과학관");
assert.equal(resolveQuestion("경영관 디플렉스").matches[0].floor, "B1층");
assert.equal(resolveQuestion("학생회관 옥상").matches[0].name, "백상응원단");
const campusRoute = resolveQuestion("디플렉스에서 사과관 어떻게 가?");
assert.equal(campusRoute.route.start, "campus-b31");
assert.equal(campusRoute.route.end, "campus-b32");
assert.equal(campusRoute.route.status, "mapped_walk");
assert.equal(resolveQuestion("건학위원회").matches[0].floor, "5층");
assert.equal(resolveQuestion("학사운영실").matches[0].building.id, "myeongjin");
assert.equal(resolveQuestion("본관에서 우산 어디서 빌려?").matches[0].floor, "3층");
assert.equal(resolveQuestion("본관 2층 화장실").matches.map(f => f.floor).join(","), "2층,2층");
assert.equal(resolveQuestion("명진관 1층인데 여자화장실은?").matches.map(f => f.floor).join(","), "2층,3층");
assert.equal(resolveQuestion("명진관 지하 1층 남자화장실").matches[0].floor, "B1층");
const mainRoute = resolveQuestion("명진관에서 본관으로 가는 법").route;
assert.equal(mainRoute.status, "mapped_walk");
assert.ok(mainRoute.distance > 0 && mainRoute.distance < 1000);
assert.ok(mainRoute.edges[0].geometry.coordinates.length > 2);
for (const from of buildings) {
  for (const to of buildings) {
    const route = findCampusRoute(from.id, to.id);
    assert.ok(["same_building", "mapped_walk", "shared_walkway"].includes(route.status),
      from.name + " → " + to.name);
  }
}
const oneWay = { points: [[127, 37.55], [127.001, 37.55]], segments: [[0, 1, false, "steps"]] };
assert.equal(findMappedWalk([37.55, 127.0002], [37.55, 127.0008], oneWay).hasSteps, true);
assert.equal(findMappedWalk([37.55, 127.0008], [37.55, 127.0002], oneWay), null);
assert.equal(findRoute("A", "C", fixture).distance, 220);
assert.equal(findRoute("C", "A", fixture).status, "unregistered");
fixture.edges.push({id: "a-c", from: "A", to: "C", verification: "verified", distance_m: null});
assert.equal(findRoute("A", "C", fixture).distance, 220);
fixture.edges.pop();
fixture.edges[0].distance_m = null;
assert.equal(findRoute("A", "C", fixture).order.join(","), "A,B,C");
assert.equal(findRoute("A", "C", fixture).distance, null);
fixture.edges[0].distance_m = true;
assert.equal(findRoute("A", "C", fixture).status, "unregistered");
`, {
  assert,
  fixture,
  expectedFacilities: JSON.parse(read(path.join(root, "data", "buildings.json")))
    .buildings.reduce((count, building) => count + building.facilities.length, 0),
});
console.log("Web search, official coordinates and route contracts passed.");

const element = () => ({
  innerHTML: "",
  style: { setProperty() {} },
  querySelector: () => ({ focus() {} }),
});
const elements = { "#content": element(), "#map-layer": element() };
const document = {
  querySelector: selector => elements[selector],
  querySelectorAll: () => [],
  addEventListener() {},
  createElement: element,
  head: { append() {} },
};
vm.runInNewContext([...sources, read(path.join(output, "app.js")), `
assert.equal((mapLayer.innerHTML.match(/data-building=/g) || []).length, 31);
setBuilding("campus-b21");
assert.match(content.innerHTML, /공식 카드에 층별 시설 안내가 없어요/);
buildingFilter = "사과관";
assert.match(buildingRows(), /사회과학관/);
assert.doesNotMatch(buildingRows(), />과학관</);
mode = "route";
draw();
assert.match(content.innerHTML, /<option value="campus-b31">경영관/);
mode = "search";
ask("명진관에서 본관으로 가는 법");
assert.match(content.innerHTML, /도보 약/);
assert.match(content.innerHTML, /OpenStreetMap 기여자/);
assert.match(mapLayer.innerHTML, /<polyline /);
`].join("\n"), { assert, document });
console.log("Building filters, map pins and route selectors passed.");
