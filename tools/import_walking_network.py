"""Extract routable outdoor pedestrian segments from a local OpenStreetMap XML extract."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree


FOOTWAYS = {"footway", "pedestrian", "path", "steps", "living_street"}
LOCAL_ROADS = {"residential", "service", "unclassified"}
DENIED = {"no", "private", "customers", "delivery", "permit", "destination"}
FOOT_ALLOWED = {"yes", "designated", "permissive"}


def tags(element):
    return {tag.attrib["k"]: tag.attrib["v"] for tag in element.findall("tag")}


def allowed(tags):
    foot = tags.get("foot")
    return foot not in DENIED and (foot in FOOT_ALLOWED or tags.get("access") not in DENIED)


def classify(tags):
    if not allowed(tags) or tags.get("indoor") == "yes" or "area:highway" in tags or tags.get("area") == "yes":
        return None
    highway = tags.get("highway")
    if highway in FOOTWAYS:
        return "steps" if highway == "steps" else "footway"
    if highway in LOCAL_ROADS or (
        highway in {"tertiary", "secondary", "primary"} and
        tags.get("sidewalk") in {"both", "left", "right", "yes"}
    ):
        return "road"
    if highway == "cycleway" and tags.get("foot") in FOOT_ALLOWED:
        return "footway"
    return None


def connected_network(points, segments):
    neighbors = [set() for _ in points]
    for start, end, *_ in segments:
        neighbors[start].add(end)
        neighbors[end].add(start)
    visited = set()
    largest = set()
    for index in range(len(points)):
        if index in visited:
            continue
        component, pending = {index}, [index]
        while pending:
            new = neighbors[pending.pop()] - component
            component.update(new)
            pending.extend(new)
        visited.update(component)
        if len(component) > len(largest):
            largest = component
    kept = sorted(largest)
    remap = {old: new for new, old in enumerate(kept)}
    return [points[index] for index in kept], [
        [remap[start], remap[end], two_way, kind]
        for start, end, two_way, kind in segments if start in largest and end in largest
    ]


def build(source, output):
    root = ElementTree.parse(source).getroot()
    all_nodes = {node.attrib["id"]: node for node in root.findall("node")}
    points, segments, indices = [], [], {}

    def index(node_id):
        if node_id not in indices:
            node = all_nodes[node_id]
            indices[node_id] = len(points)
            points.append([float(node.attrib["lon"]), float(node.attrib["lat"])])
        return indices[node_id]

    blocked = {node_id for node_id, node in all_nodes.items() if not allowed(tags(node))}
    for way in root.findall("way"):
        info = tags(way)
        kind = classify(info)
        if kind is None:
            continue
        refs = [node.attrib["ref"] for node in way.findall("nd")]
        direction = info.get("oneway:foot")
        for start, end in zip(refs, refs[1:]):
            if start == end or start in blocked or end in blocked:
                continue
            if start not in all_nodes or end not in all_nodes:
                continue
            if direction == "-1":
                start, end = end, start
            segments.append([index(start), index(end), direction not in {"yes", "1", "true", "-1"}, kind])

    if not segments:
        raise ValueError("No pedestrian segments found in the extract.")
    points, segments = connected_network(points, segments)
    network = {
        "source": "OpenStreetMap",
        "source_url": "https://www.openstreetmap.org/copyright",
        "license": "ODbL-1.0",
        "bounds": root.find("bounds").attrib,
        "points": points,
        "segments": segments,
    }
    output.write_text(json.dumps(network, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "data" / "walking_network.json")
    args = parser.parse_args()
    build(args.source, args.output)
