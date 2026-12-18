"""Build local, subtractive CAD features from verified dimensions."""

from itertools import combinations, product
from math import hypot, sqrt

from .drawing import DrawingError


FEATURE_LABELS = {
    "corner_chamfer": "角の面取り",
    "ring_groove": "外周の段付き溝",
    "top_pocket": "上面の浅いポケット",
    "end_recess": "端面の環状凹部",
    "through_holes": "取付穴",
}
PROFILE_FEATURES = FEATURE_LABELS.keys() - {"through_holes"}


def local_solid(program, ref):
    placements = []
    op = program.operations[ref]
    while op.op == "instance":
        placements.append(op.params)
        op = program.operations[op.params["source"]]
    return op, placements


def candidates(base, used, holes, *, allow_profile):
    edits = {}
    if holes and base.op in {"box", "cylinder"}:
        edits["through_holes"] = holes
    if allow_profile and base.op == "box":
        length, depth, height = base.params["size"]
        width = round(min(4, min(length, depth) / 10), 6)
        if width >= 0.01:
            edits["corner_chamfer"] = {"width_mm": width}
        if "corner_chamfer" in used:
            pocket = {"length_mm": round(length * 0.6, 6), "width_mm": round(depth * 0.5, 6),
                      "depth_mm": round(min(2, height / 4), 6)}
            if min(pocket.values()) >= 0.01:
                edits["top_pocket"] = pocket
    if allow_profile and base.op == "cylinder":
        radius, height = base.params["radius"], base.params["height"]
        depth = round(min(2, radius / 8), 6)
        groove_height = round(height / 4, 6)
        if min(depth, groove_height) >= 0.01:
            edits["ring_groove"] = {"depth_mm": depth, "height_mm": groove_height}
        if "ring_groove" in used:
            recess = {"outer_radius_mm": round(radius * 0.72, 6), "inner_radius_mm": round(radius * 0.32, 6),
                      "depth_mm": round(min(2.5, height / 5), 6)}
            if min(recess.values()) >= 0.01:
                edits["end_recess"] = recess
    return {name: parameters for name, parameters in edits.items() if name not in used}


def validate_holes(base, features):
    if "through_holes" not in features:
        return
    holes = features["through_holes"]
    radius = holes["diameter_mm"] / 2
    centers = holes["centers_mm"]
    if any(hypot(a[0] - b[0], a[1] - b[1]) <= 2 * radius for a, b in combinations(centers, 2)):
        raise DrawingError("取付穴同士が重なるか接しています。")
    if base.op == "box":
        width, depth, _ = base.params["size"]
        inset = features.get("corner_chamfer", {}).get("width_mm", 0)
        fits = all(
            abs(x) + radius < width / 2
            and abs(y) + radius < depth / 2
            and (not inset or abs(x) + abs(y) + sqrt(2) * radius < (width + depth) / 2 - inset)
            for x, y in centers
        )
    else:
        inset = features.get("ring_groove", {}).get("depth_mm", 0)
        fits = all(hypot(x, y) + radius + inset < base.params["radius"] for x, y in centers)
    if not fits:
        raise DrawingError("取付穴が外周または既存の詳細形状と干渉します。")
    pocket = features.get("top_pocket")
    if pocket and any(
        hypot(max(abs(x) - pocket["length_mm"] / 2, 0), max(abs(y) - pocket["width_mm"] / 2, 0)) <= radius
        for x, y in centers
    ):
        raise DrawingError("取付穴が上面ポケットと重なるか接しています。")
    recess = features.get("end_recess")
    if recess and any(
        hypot(x, y) + radius >= recess["inner_radius_mm"] and hypot(x, y) - radius <= recess["outer_radius_mm"]
        for x, y in centers
    ):
        raise DrawingError("取付穴が端面の環状凹部と重なるか接しています。")


def add_feature(drawing, program, part, output, name, features, *, fixed_holes=None):
    """Append a feature in part coordinates and retain the original placement."""
    base, _ = local_solid(program, part)
    current, placements = local_solid(program, output)
    validate_holes(base, {"through_holes": fixed_holes, **features} if fixed_holes else features)
    params = features[name]
    existing = set(program.operations)
    added = []
    next_id = len(existing) + 1

    def add(op, **values):
        nonlocal next_id
        while f"detail_{next_id}" in existing:
            next_id += 1
        ref = f"detail_{next_id}"
        next_id += 1
        added.append({"id": ref, "op": op, **values})
        return ref

    x, y, z = base.params["center"]
    thickness = base.params["size"][2] if base.op == "box" else base.params["height"]
    # Extend cutting tools beyond the faces to avoid coincident end faces.
    margin = 0.05
    if name == "corner_chamfer":
        width, depth, _ = base.params["size"]
        cut = params["width_mm"]
        tools = []
        for sx, sy in product((-1, 1), repeat=2):
            cx, cy = x + sx * width / 2, y + sy * depth / 2
            profile = [[cx - sx * (cut + margin), cy + sy * margin],
                       [cx + sx * margin, cy - sy * (cut + margin)],
                       [cx + sx * margin, cy + sy * margin]]
            if sx != sy:
                profile.reverse()
            tool = add("extrude", profile=profile, height=thickness + 2 * margin)
            tools.append(add("instance", source=tool, translation=[0, 0, z - thickness / 2 - margin],
                             rotate_deg=[0, 0, 0]))
    elif name == "ring_groove":
        radius = base.params["radius"]
        outer = add("cylinder", center=[x, y, z], radius=radius + margin, height=params["height_mm"])
        inner = add("cylinder", center=[x, y, z], radius=radius - params["depth_mm"],
                    height=params["height_mm"] + 2 * margin)
        tools = [add("difference", base=outer, tools=[inner])]
    elif name in {"top_pocket", "end_recess"}:
        depth = params["depth_mm"]
        center = [x, y, z + thickness / 2 - (depth - margin) / 2]
        height = depth + margin
        if name == "top_pocket":
            tools = [add("box", center=center, size=[params["length_mm"], params["width_mm"], height])]
        else:
            outer = add("cylinder", center=center, radius=params["outer_radius_mm"], height=height)
            inner = add("cylinder", center=center, radius=params["inner_radius_mm"], height=height + 2 * margin)
            tools = [add("difference", base=outer, tools=[inner])]
    else:
        tools = [add("cylinder", center=[x + dx, y + dy, z], radius=params["diameter_mm"] / 2,
                     height=thickness + 2 * margin) for dx, dy in params["centers_mm"]]
    new = add("difference", base=current.id, tools=tools)
    for placement in reversed(placements):
        new = add("instance", source=new, translation=list(placement["translation"]),
                  rotate_deg=list(placement["rotate_deg"]))
    added[-1]["layer"] = program.operations[output].layer
    return {**drawing, "operations": [*drawing["operations"], *added],
            "outputs": [new if ref == output else ref for ref in drawing["outputs"]]}, new
