"""Execute only registered operations through the AutoCAD ActiveX ModelSpace API."""

from math import radians

from .drawing import DrawingError
from .program import Operation, Program, references
from .activex_extended import ExtendedActiveX, SIMPLE_CALLS


AC_UNION = 0
AC_SUBTRACTION = 2
AXES = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


class ActiveXProgram(ExtendedActiveX):
    def __init__(self, doc, double_array, dispatch_array, bool_ref, com_error,
                 integer_array=tuple, null_dispatch=lambda: None):
        self.doc = doc
        self.space = doc.ModelSpace
        self.array = double_array
        self.dispatch_array = dispatch_array
        self.bool_ref = bool_ref
        self.com_error = com_error
        self.integer_array = integer_array
        self.null_dispatch = null_dispatch
        self.blocks = {}

    def _point(self, xy):
        return self.array((*xy, 0.0))

    def _polyline(self, points, closed):
        coords = tuple(coordinate for point in points for coordinate in point)
        entity = self.space.AddLightWeightPolyline(self.array(coords))
        entity.Elevation = 0.0
        entity.Closed = closed
        return entity

    def _line(self, p):
        return self.space.AddLine(self._point(p["start"]), self._point(p["end"]))

    def _polyline_op(self, p):
        return self._polyline(p["vertices"], p["closed"])

    def _rectangle(self, p):
        x, y = p["corner"]
        w, h = p["width"], p["height"]
        return self._polyline(((x, y), (x + w, y), (x + w, y + h), (x, y + h)), True)

    def _circle(self, p):
        return self.space.AddCircle(self._point(p["center"]), p["radius"])

    def _arc(self, p):
        return self.space.AddArc(self._point(p["center"]), p["radius"],
                                 radians(p["start_deg"] % 360), radians(p["end_deg"] % 360))

    def _ellipse(self, p):
        return self.space.AddEllipse(self._point(p["center"]), self._point(p["major_axis"]), p["ratio"])

    def _text(self, p):
        return self.space.AddText(p["text"], self._point(p["position"]), p["height"])

    def _dimension(self, p):
        return self.space.AddDimAligned(self._point(p["start"]), self._point(p["end"]), self._point(p["label_at"]))

    def _box(self, p):
        return self.space.AddBox(self.array(p["center"]), *p["size"])

    def _cylinder(self, p):
        return self.space.AddCylinder(self.array(p["center"]), p["radius"], p["height"])

    def _sphere(self, p):
        return self.space.AddSphere(self.array(p["center"]), p["radius"])

    def _cone(self, p):
        return self.space.AddCone(self.array(p["center"]), p["radius"], p["height"])

    def _extrude(self, p):
        before = self.space.Count
        region, profile = self._make_region(p["profile"])
        result = self.space.AddExtrudedSolid(region, p["height"], 0.0)
        self._remove_construction(before + 1, region, profile)
        return result

    PRIMITIVES = {
        "line": _line, "polyline": _polyline_op, "rectangle": _rectangle, "circle": _circle,
        "arc": _arc, "ellipse": _ellipse, "text": _text, "dimension": _dimension,
        "box": _box, "cylinder": _cylinder, "sphere": _sphere, "cone": _cone, "extrude": _extrude,
    }

    def _place(self, entity, p):
        origin = self.array((0, 0, 0))
        for axis, angle in zip(AXES, p["rotate_deg"]):
            if angle:
                entity.Rotate3D(origin, self.array(axis), radians(angle))
        if any(p["translation"]):
            entity.Move(origin, self.array(p["translation"]))
        return entity

    def _boolean(self, target, tool, mode):
        if mode == "intersection":
            interference = target.CheckInterference(tool, True, self.bool_ref())
            if interference is None or interference.Volume <= 0:
                raise DrawingError("積演算の共通体積がありません。")
            target.Delete()
            tool.Delete()
            return interference
        before = self.space.Count
        volume_before = target.Volume
        target.Boolean(AC_SUBTRACTION if mode == "difference" else AC_UNION, tool)
        volume_after = target.Volume
        if volume_after <= 0:
            raise DrawingError("ブール演算結果の体積が正ではありません。")
        if mode == "difference" and volume_after >= volume_before:
            raise DrawingError("差演算で母材の体積が減りませんでした。工具の位置を確認してください。")
        if self.space.Count == before:
            tool.Delete()
        return target

    def _create(self, program: Program, op: Operation):
        try:
            if op.op in self.PRIMITIVES:
                return self.PRIMITIVES[op.op](self, op.params)
            if op.op in SIMPLE_CALLS:
                return self._simple_call(op.op, op.params)
            if op.op in self.EXTENDED_BUILDERS:
                return self.EXTENDED_BUILDERS[op.op](self, op.params)
            if op.op == "block_insert":
                return self._block(program, op)
            refs = references(op)
            entity = self._create(program, program.operations[refs[0]])
            if op.op in self.EXTENDED_TRANSFORMS:
                return self.EXTENDED_TRANSFORMS[op.op](self, entity, op.params)
            if op.op == "instance":
                return self._place(entity, op.params)
            for ref in refs[1:]:
                tool = self._create(program, program.operations[ref])
                entity = self._boolean(entity, tool, op.op)
            return entity
        except self.com_error as error:
            raise DrawingError(f"{op.id} ({op.op}) のAutoCAD API呼び出しに失敗しました。{error}") from error

    def execute(self, program: Program):
        for name, color in program.layers.items():
            try:
                layer = self.doc.Layers.Item(name)
            except self.com_error:
                layer = self.doc.Layers.Add(name)
            layer.Color = color
        created = 0
        for output in program.outputs:
            operation = program.operations[output]
            before = self.space.Count
            result = self._create(program, operation)
            objects = result if isinstance(result, tuple) else (result,)
            if not objects or self.space.Count != before + len(objects):
                raise DrawingError(f"{output} の作図後の要素数が一致しません。")
            for entity in objects:
                entity.Layer = operation.layer
                if program.results[output] == "solid" and entity.Volume <= 0:
                    raise DrawingError(f"{output} の体積が正ではありません。")
            created += len(objects)
        return created
