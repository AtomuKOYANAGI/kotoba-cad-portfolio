"""Shrink a box in place and rebuild its recorded machining."""

from math import hypot

from .detail_features import add_feature, validate_holes
from .drawing import DrawingError
from .program import compile_program, references


BOX_FEATURES = ("corner_chamfer", "top_pocket", "through_holes")


def _inputs(program, roots):
    inputs = set()
    pending = list(roots)
    while pending:
        ref = pending.pop()
        if ref not in inputs:
            inputs.add(ref)
            pending.extend(references(program.operations[ref]))
    return inputs


def resize_info(program, part, output, features, mates):
    base = program.operations[part]
    if base.op != "box" or features.keys() - set(BOX_FEATURES):
        return False
    current = output
    for _ in features:
        op = program.operations[current]
        if op.op != "difference":
            return False
        current = op.params["base"]
    if current != part or part in _inputs(program, set(program.outputs) - {output}):
        return False
    x, y, z = base.params["center"]
    length, width, height = base.params["size"]
    for mate in mates:
        other = program.operations.get(mate)
        if other is None or other.op != "box":
            return False
        ox, oy, oz = other.params["center"]
        ol, ow, oh = other.params["size"]
        # A mounted box may shrink towards its centre while retaining its seating plane.
        if (abs(z - height / 2 - oz - oh / 2) > 1e-6
                or abs(x - ox) + length / 2 > ol / 2
                or abs(y - oy) + width / 2 > ow / 2):
            return False
    return True


def _seats_on(base, size, host, features):
    x, y, _ = base.params["center"]
    ox, oy, _ = host.params["center"]
    half_length, half_width = (value / 2 for value in host.params["size"][:2])
    corner = features.get("corner_chamfer", {}).get("width_mm", 0)
    pocket = features.get("top_pocket")
    holes = features.get("through_holes")
    # Midpoints just inside the four sides witness contact away from the resized box's chamfered corners.
    dx, dy = size[0] / 2 - 1e-6, size[1] / 2 - 1e-6
    for px, py in ((x + dx, y), (x - dx, y), (x, y + dy), (x, y - dy)):
        u, v = px - ox, py - oy
        if (abs(u) >= half_length or abs(v) >= half_width
                or abs(u) + abs(v) >= half_length + half_width - corner):
            continue
        if pocket and abs(u) <= pocket["length_mm"] / 2 and abs(v) <= pocket["width_mm"] / 2:
            continue
        if holes and any(hypot(u - hx, v - hy) <= holes["diameter_mm"] / 2 for hx, hy in holes["centers_mm"]):
            continue
        return True
    return False


def shrink_box(drawing, program, part, output, size, features, supports):
    base = program.operations[part]
    before = base.params["size"]
    if tuple(size) == before or any(after > old for after, old in zip(size, before)):
        raise DrawingError("外形縮小では、各寸法を今の寸法以下にし、少なくとも一方向を小さくしてください。")
    length, width, height = size
    if "corner_chamfer" in features and 2 * features["corner_chamfer"]["width_mm"] >= min(length, width):
        raise DrawingError("縮小後の外形に既存の面取りが収まりません。")
    pocket = features.get("top_pocket")
    if pocket and (pocket["length_mm"] >= length or pocket["width_mm"] >= width or pocket["depth_mm"] >= height):
        raise DrawingError("縮小後の外形に既存のポケットが収まりません。")
    if any(not _seats_on(base, size, program.operations[mate], machining) for mate, machining in supports):
        raise DrawingError("縮小後に下側部品との着座を確認できません。長さと幅を見直してください。")
    x, y, z = base.params["center"]
    center = [x, y, z + (height - before[2]) / 2]
    old_chain = _inputs(program, (output,))
    keep = _inputs(program, {part, *(set(program.operations) - old_chain), *(set(program.outputs) - {output})})
    operations = [
        {**row, "size": list(size), "center": center} if row["id"] == part else row
        for row in drawing["operations"] if row["id"] in keep
    ]
    rebuilt = {**drawing, "operations": operations,
               "outputs": [part if ref == output else ref for ref in drawing["outputs"]]}
    checked = compile_program(rebuilt)
    validate_holes(checked.operations[part], features)
    output = part
    for name in BOX_FEATURES:
        if name in features:
            rebuilt, output = add_feature(rebuilt, checked, part, output, name, features)
            checked = compile_program(rebuilt)
    return rebuilt, output
