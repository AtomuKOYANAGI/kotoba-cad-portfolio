"""Bound ActiveX method calls for the expanded catalog."""

import math

from .drawing import DrawingError


AC_LINE_NO_ARROW = 0
AC_LINE_WITH_ARROW = 2
AC_HATCH_PREDEFINED = 1


def _flat(points):
    return tuple(coordinate for point in points for coordinate in point)


def _literal(value):
    """Escape the characters that begin MText formatting or field codes."""
    return (value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
            .replace("%<", "% <").replace("\n", "\\P"))


# Each argument is passed in the exact order of its ActiveX signature.
SIMPLE_CALLS = {
    "point": ("AddPoint", ("position:xyz",)),
    "ray": ("AddRay", ("base:xyz", "through:xyz")),
    "xline": ("AddXline", ("base:xyz", "through:xyz")),
    "spline": ("AddSpline", ("vertices:flat", "start_tangent:xyz", "end_tangent:xyz")),
    "trace": ("AddTrace", ("vertices:flat_xy",)),
    "grid_mesh": ("Add3DMesh", ("rows", "columns", "vertices:flat")),
    "tolerance": ("AddTolerance", ("text", "position:xy", "direction:xy")),
    "dim_rotated": ("AddDimRotated", ("start:xy", "end:xy", "label_at:xy", "angle_deg:rad")),
    "dim_radial": ("AddDimRadial", ("center:xy", "chord:xy", "leader")),
    "dim_diametric": ("AddDimDiametric", ("chord:xy", "far_chord:xy", "leader")),
    "dim_angular": ("AddDimAngular", ("vertex:xy", "start:xy", "end:xy", "label_at:xy")),
    "dim_threepoint": ("AddDim3PointAngular", ("vertex:xy", "start:xy", "end:xy", "label_at:xy")),
    "dim_ordinate": ("AddDimOrdinate", ("point:xy", "leader_end:xy", "x_axis")),
    "dim_arc": ("AddDimArc", ("center:xy", "start:xy", "end:xy", "label_at:xy")),
    "dim_jogged": ("AddDimRadialLarge", ("center:xy", "chord:xy", "override:xy", "jog:xy", "angle_deg:rad")),
    "wedge": ("AddWedge", ("center:xyz", "size:spread")),
    "torus": ("AddTorus", ("center:xyz", "radius", "tube")),
    "elliptical_cylinder": ("AddEllipticalCylinder", ("center:xyz", "major", "minor", "height")),
    "elliptical_cone": ("AddEllipticalCone", ("center:xyz", "major", "minor", "height")),
}


def _strip(points):
    a, b, c, d = points
    return a, b, d, c


class ExtendedActiveX:
    def _simple_call(self, key, p):
        method, fields = SIMPLE_CALLS[key]
        args = []
        for field in fields:
            name, _, use = field.partition(":")
            value = p[name]
            if use == "spread":
                args.extend(value)
                continue
            if use == "xy":
                value = self._point(value)
            elif use == "xyz":
                value = self.array(value)
            elif use == "flat":
                value = self.array(_flat(value))
            elif use == "flat_xy":
                value = self.array(_flat((*point, 0) for point in value))
            elif use == "rad":
                value = math.radians(value)
            args.append(value)
        return getattr(self.space, method)(*args)

    def _polyline3d(self, p):
        entity = self.space.Add3DPoly(self.array(_flat(p["vertices"])))
        entity.Closed = p["closed"]
        return entity

    def _face(self, p):
        points = p["vertices"]
        if len(points) == 3:
            points = (*points, points[-1])
        return self.space.Add3DFace(*(self.array(pt) for pt in points))

    def _flat_fill(self, p):
        points = p["vertices"]
        if len(points) == 3:
            points = (*points, points[-1])
        return self.space.AddSolid(*(self._point(pt) for pt in _strip(points)))

    def _polyface(self, p):
        faces = (row if len(row) == 4 else (*row, 0) for row in p["faces"])
        return self.space.AddPolyfaceMesh(self.array(_flat(p["vertices"])), self.integer_array(_flat(faces)))

    def _make_region(self, profile):
        sketch = self._polyline(profile, True)
        regions = self.space.AddRegion(self.dispatch_array((sketch,)))
        if len(regions) != 1:
            raise DrawingError("断面から単一の領域を生成できませんでした。")
        return regions[0], sketch

    def _remove_construction(self, expected_count, *geometry):
        # AddRegion やブール演算で既に消去された要素もある。
        for entity in geometry:
            if self.space.Count <= expected_count:
                break
            try:
                entity.Delete()
            except self.com_error:
                continue

    def _region(self, p):
        before = self.space.Count
        region, sketch = self._make_region(p["profile"])
        self._remove_construction(before + 1, sketch)
        return region

    def _hatch(self, p):
        boundary = self._polyline(p["outer"], True)
        inner = tuple(self._polyline(hole, True) for hole in p["holes"])
        outer_array = self.dispatch_array((boundary,))
        inner_arrays = tuple(self.dispatch_array((loop,)) for loop in inner)
        hatch = self.space.AddHatch(AC_HATCH_PREDEFINED, p["pattern"], False)
        hatch.AppendOuterLoop(outer_array)
        for loop in inner_arrays:
            hatch.AppendInnerLoop(loop)
        if p["pattern"] != "SOLID":
            hatch.PatternScale = p["scale"]
            hatch.PatternAngle = math.radians(p["angle_deg"])
        hatch.Evaluate()
        for helper in (boundary, *inner):
            helper.Delete()
        return hatch

    def _mtext(self, p):
        note = self.space.AddMText(self._point(p["position"]), p["width"], _literal(p["text"]))
        note.Height = p["height"]
        return note

    def _leader(self, p):
        kind = AC_LINE_WITH_ARROW if p["arrow"] else AC_LINE_NO_ARROW
        return self.space.AddLeader(self.array(_flat(p["vertices"])), self.null_dispatch(), kind)

    def _table(self, p):
        rows = p["cells"]
        table = self.space.AddTable(self._point(p["position"]), len(rows), len(rows[0]), p["row_height"], p["col_width"])
        table.RegenerateTableSuppressed = True
        try:
            for row, cells in enumerate(rows):
                for col, value in enumerate(cells):
                    if value:
                        table.SetText(row, col, _literal(value))
        finally:
            table.RegenerateTableSuppressed = False
        return table

    def _revolve(self, p):
        before = self.space.Count
        region, sketch = self._make_region(p["profile"])
        unit = math.hypot(*p["axis"])
        axis = tuple(component / unit for component in p["axis"])
        result = self.space.AddRevolvedSolid(region, self._point(p["axis_point"]), self._point(axis), math.radians(p["angle_deg"]))
        self._remove_construction(before + 1, region, sketch)
        return result

    def _sweep(self, p):
        before = self.space.Count
        path = p["path"]
        region, sketch = self._make_region(p["profile"])
        if len(path) == 2:
            route = self.space.AddLine(*(self.array(pt) for pt in path))
        else:
            route = self.space.Add3DPoly(self.array(_flat(path)))
        result = self.space.AddExtrudedSolidAlongPath(region, route)
        self._remove_construction(before + 1, route, region, sketch)
        return result

    def _scale(self, source, p):
        source.ScaleEntity(self.array(p["base"]), p["factor"])
        return source

    def _mirror(self, source, p):
        result = source.Mirror(self._point(p["start"]), self._point(p["end"]))
        source.Delete()
        return result

    def _mirror3d(self, source, p):
        result = source.Mirror3D(*(self.array(pt) for pt in p["plane"]))
        source.Delete()
        return result

    def _rotate(self, source, p):
        source.Rotate(self.array(p["base"]), math.radians(p["angle_deg"]))
        return source

    def _move(self, source, p):
        source.Move(self.array((0, 0, 0)), self.array(p["translation"]))
        return source

    def _offset(self, source, p):
        result = tuple(source.Offset(p["distance"]) or ())
        source.Delete()
        return result

    def _explode(self, source, _p):
        before = self.space.Count
        result = tuple(source.Explode() or ())
        if self.space.Count == before + len(result):
            source.Delete()
        return result

    def _rect_array(self, source, p):
        result = tuple(source.ArrayRectangular(*p["counts"], *p["spacing"]) or ())
        if len(result) + 1 != math.prod(p["counts"]):
            raise DrawingError("矩形配列の生成数が指定値と一致しません。")
        return (source, *result)

    def _polar_array(self, source, p):
        result = tuple(source.ArrayPolar(p["count"], math.radians(p["angle_deg"]), self.array(p["base"])) or ())
        if len(result) + 1 != p["count"]:
            raise DrawingError("円形配列の生成数が指定値と一致しません。")
        return (source, *result)

    def _section(self, source, p):
        result = source.SectionSolid(*(self.array(pt) for pt in p["plane"]))
        if result is None or result.Area <= 0:
            raise DrawingError("断面に正の面積がありません。")
        source.Delete()
        return result

    def _slice(self, source, p):
        original_volume = source.Volume
        result = source.SliceSolid(*(self.array(pt) for pt in p["plane"]), p["negative"])
        if p["negative"]:
            if result is None:
                raise DrawingError("切断平面の負側に立体を得られませんでした。")
            source.Delete()
        else:
            result = source
        if not 0 < result.Volume < original_volume:
            raise DrawingError("切断面が立体を分割しませんでした。")
        return result

    def _block(self, program, op):
        parent = self.space
        if op.id not in self.blocks:
            name = f"CADP_{len(self.blocks) + 1}_{op.id}"
            self.blocks[op.id] = name
            self.space = self.doc.Blocks.Add(self.array((0, 0, 0)), name)
            try:
                for ref in op.params["members"]:
                    item = program.operations[ref]
                    self._create(program, item).Layer = item.layer
            finally:
                self.space = parent
        p = op.params
        scale = p["factor"]
        return parent.InsertBlock(self.array(p["position"]), self.blocks[op.id], scale, scale, scale, math.radians(p["angle_deg"]))

    EXTENDED_BUILDERS = {
        "polyline3d": _polyline3d, "face": _face, "flat_fill": _flat_fill, "polyface": _polyface,
        "region": _region, "hatch": _hatch, "mtext": _mtext, "leader": _leader, "table": _table,
        "revolve": _revolve, "sweep": _sweep,
    }
    EXTENDED_TRANSFORMS = {
        "scale": _scale, "mirror": _mirror, "mirror3d": _mirror3d, "rotate": _rotate, "move": _move,
        "offset": _offset, "explode": _explode, "rect_array": _rect_array, "polar_array": _polar_array,
        "section": _section, "slice": _slice,
    }
