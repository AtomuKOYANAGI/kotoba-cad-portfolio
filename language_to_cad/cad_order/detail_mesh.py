"""Tessellate the same checked JSON drawings used for DWG output."""

from .drawing import DrawingError
from .program import compile_program


def preview_models(drawings, aliases):
    try:
        from tools.verify_solids import COLORS, construct
    except ImportError as error:
        raise DrawingError("3D表示にはCadQueryが必要です。py -3.12 -m pip install cadquery") from error

    views = {}
    for view, drawing in drawings.items():
        program = compile_program(drawing)
        names = {refs[view]: part for part, refs in aliases.items() if view in refs}
        solid_ids = tuple(ref for ref in program.outputs if program.results[ref] == "solid")
        solids = construct(program, solid_ids) if solid_ids else {}
        parts = []
        for ref, shape in solids.items():
            op = program.operations[ref]
            points, triangles = shape.tessellate(0.05, 0.15)
            parts.append({
                "id": names.get(ref, ref), "ref": ref,
                "color": COLORS.get(program.layers.get(op.layer), "#739cbb"),
                "points": [round(value, 5) for point in points for value in point.toTuple()],
                "indices": [index for triangle in triangles for index in triangle],
                "volume": round(shape.Volume(), 5),
            })
        lines = []
        for ref in program.outputs:
            op = program.operations[ref]
            if op.op != "polyline3d":
                continue
            vertices = list(op.params["vertices"])
            if op.params["closed"]:
                vertices.append(vertices[0])
            lines.append([round(value, 5) for point in vertices for value in point])
        views[view] = {"parts": parts, "lines": lines}
    return views
