"""Optional, independent OpenCascade verification and STEP export for JSON v2."""

from argparse import ArgumentParser
from functools import lru_cache
from itertools import combinations
import json
import math
from pathlib import Path

import cadquery as cq

from cad_order.drawing import DrawingError, decode_drawing
from cad_order.program import Program, compile_program, references


def _centered(origin, extents):
    return cq.Vector(*(point - length / 2 for point, length in zip(origin, extents)))


def _box(p):
    return cq.Solid.makeBox(*p["size"], _centered(p["center"], p["size"]))


def _cylinder(p):
    return cq.Solid.makeCylinder(p["radius"], p["height"], _centered(p["center"], (0, 0, p["height"])))


def _sphere(p):
    return cq.Solid.makeSphere(p["radius"], cq.Vector(*p["center"]), angleDegrees1=-90, angleDegrees2=90)


def _cone(p):
    return cq.Solid.makeCone(p["radius"], 0, p["height"], _centered(p["center"], (0, 0, p["height"])))


def _extrude(p):
    return cq.Workplane("XY").polyline(list(p["profile"])).close().extrude(p["height"]).val()


def _torus(p):
    return cq.Solid.makeTorus(p["radius"], p["tube"], p["center"])


def _elliptical_cylinder(p):
    shape = cq.Workplane("XY").ellipse(p["major"], p["minor"]).extrude(p["height"]).val()
    return shape.translate(_centered(p["center"], (0, 0, p["height"])))


def _wire(points):
    return cq.Wire.makePolygon([(*point, 0) for point in points], close=True)


def _revolve(p):
    origin = (*p["axis_point"], 0)
    axis_end = tuple(a + b for a, b in zip(origin, (*p["axis"], 0)))
    return cq.Solid.revolve(_wire(p["profile"]), [], p["angle_deg"], origin, axis_end)


def _sweep(p):
    path = cq.Wire.makePolygon(p["path"])
    return cq.Solid.sweep(_wire(p["profile"]), [], path, transitionMode="round")


PRIMITIVES = {
    "box": _box, "cylinder": _cylinder, "sphere": _sphere, "cone": _cone, "extrude": _extrude,
    "torus": _torus, "elliptical_cylinder": _elliptical_cylinder, "revolve": _revolve, "sweep": _sweep,
}
AXES = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def _instance(shape, p):
    for axis, angle in zip(AXES, p["rotate_deg"]):
        if angle:
            shape = shape.rotate((0, 0, 0), axis, angle)
    return shape.translate(p["translation"]) if any(p["translation"]) else shape


def _normal(plane):
    origin, second, third = (cq.Vector(*point) for point in plane)
    return origin, (second - origin).cross(third - origin).normalized()


def _transform(mode, shape, p):
    if mode == "instance":
        return _instance(shape, p)
    if mode == "move":
        return shape.translate(p["translation"])
    if mode in {"rotate", "scale"}:
        origin = cq.Vector(*p["base"])
        if mode == "rotate":
            return shape.rotate(origin, origin + cq.Vector(0, 0, 1), p["angle_deg"])
        return shape.translate(origin.multiply(-1)).scale(p["factor"]).translate(origin)
    if mode == "mirror":
        a, b = p["start"], p["end"]
        return shape.mirror((b[1] - a[1], a[0] - b[0], 0), (*a, 0))
    origin, normal = _normal(p["plane"])
    if mode == "mirror3d":
        return shape.mirror(normal, origin)
    if p["negative"]:
        normal = normal.multiply(-1)
    bounds = shape.BoundingBox()
    extent = 2 * ((bounds.center - origin).Length + bounds.DiagonalLength + 1)
    halfspace = cq.Workplane(cq.Plane(origin, normal=normal)).box(extent, extent, extent, centered=(True, True, False)).val()
    cut = shape.intersect(halfspace)
    if not 0 < cut.Volume() < shape.Volume() - 1e-8:
        raise DrawingError("切断面が立体を分割しませんでした。")
    return cut


TRANSFORMS = {"instance", "move", "scale", "rotate", "mirror", "mirror3d", "slice"}
BOOLEAN = {"union", "intersection", "difference"}


def construct(program: Program, selected: tuple[str, ...] | None = None) -> dict:
    @lru_cache(maxsize=None)
    def create(ref):
        op = program.operations[ref]
        mode = op.op
        if mode in PRIMITIVES:
            return PRIMITIVES[mode](op.params)
        if mode not in TRANSFORMS | BOOLEAN:
            raise DrawingError(f"{ref}: OpenCascade検証での再現対象外の命令です。{mode}")
        first, *other = references(op)
        shape = create(first)
        if mode in TRANSFORMS:
            return _transform(mode, shape, op.params)
        for other_ref in other:
            other_shape = create(other_ref)
            old_volume = shape.Volume()
            if mode == "union":
                shape = shape.fuse(other_shape)
            elif mode == "intersection":
                shape = shape.intersect(other_shape)
            else:
                shape = shape.cut(other_shape)
                if shape.Volume() >= old_volume - 1e-8:
                    raise DrawingError(f"{ref}: 工具 {other_ref} で体積が減りません。")
            if shape.Volume() <= 1e-8:
                raise DrawingError(f"{ref}: ブール演算結果に体積がありません。")
        return shape

    chosen = selected or tuple(name for name in program.outputs if program.results[name] == "solid")
    if any(name not in program.outputs or program.results[name] != "solid" for name in chosen):
        raise DrawingError("検証用のIDは出力に含まれる3D立体を指定してください。")
    solids = {name: create(name) for name in chosen}
    if not solids:
        raise DrawingError("検証対象の3D出力がありません。")
    for name, shape in solids.items():
        if not shape.isValid() or not math.isfinite(shape.Volume()) or shape.Volume() <= 0:
            raise DrawingError(f"{name}: B-rep形状または体積が無効です。")
    return solids


COLORS = {8: "#263746", 151: "#739cbb", 160: "#2472ab", 30: "#ee9b31", 7: "#b6c7d3", 140: "#15878a"}


def save_step(program, solids, location):
    assembly = cq.Assembly(name="CAD Program")
    for name, shape in solids.items():
        layer = program.operations[name].layer
        color = COLORS.get(program.layers.get(layer), "#739cbb")
        rgb = tuple(int(color[i:i+2], 16) / 255 for i in (1, 3, 5))
        assembly.add(shape, name=name, color=cq.Color(*rgb))
    assembly.export(str(location))


def overlap_report(solids: dict) -> list[dict]:
    bounds = {name: shape.BoundingBox() for name, shape in solids.items()}
    overlaps = []
    for (first, a), (second, b) in combinations(solids.items(), 2):
        box_a, box_b = bounds[first], bounds[second]
        if (box_a.xmax <= box_b.xmin or box_b.xmax <= box_a.xmin
                or box_a.ymax <= box_b.ymin or box_b.ymax <= box_a.ymin
                or box_a.zmax <= box_b.zmin or box_b.zmax <= box_a.zmin):
            continue
        volume = a.intersect(b).Volume()
        if volume > 1e-3:
            overlaps.append({"parts": [first, second], "common_volume_mm3": round(volume, 6)})
    return overlaps


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("--step", type=Path)
    parser.add_argument("--only", action="append", help="出力IDで検証する立体を指定。複数回指定可能")
    parser.add_argument("--check-overlaps", action="store_true", help="出力する各立体間の共通体積を検査")
    opts = parser.parse_args()
    program = compile_program(decode_drawing(opts.program.read_text(encoding="utf-8-sig")))
    solids = construct(program, tuple(opts.only or ()))
    if opts.step:
        if opts.step.exists() or opts.step.suffix.lower() not in (".step", ".stp"):
            parser.error("新規出力先の.stepファイル名を指定してください。")
        save_step(program, solids, opts.step)
    report = {"volumes_mm3": {name: round(shape.Volume(), 6) for name, shape in solids.items()}}
    if opts.check_overlaps:
        report["overlaps"] = overlap_report(solids)
    print(json.dumps(report, indent=2))
    return 2 if report.get("overlaps") else 0


if __name__ == "__main__":
    raise SystemExit(main())
