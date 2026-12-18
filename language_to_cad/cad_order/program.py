"""Version 2 CAD programs: validated operations, references and outputs."""

from dataclasses import dataclass
from itertools import combinations
from importlib.resources import files
import json
import math
import re

from .drawing import DrawingError, _unique_keys
from .language import normalize
from .extended_validation import UNHANDLED, convert, validate_extended
from .operation_specs import EXTENDED_ALIASES, EXTENDED_SPECS, OperationSpec


MAX_COORD = 1_000_000
MAX_OPERATIONS = 512
MAX_VERTICES = 256
MAX_BUILD_STEPS = 4096
MAX_DEPTH = 24
MIN_LENGTH = 0.000001
ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}")


SPECS = {
    "line": OperationSpec("線分", "2D・曲線", "curve", (("start", "始点", "xy"), ("end", "終点", "xy")), "AddLine"),
    "polyline": OperationSpec("ポリライン", "2D・曲線", "curve", (("vertices", "頂点", "points"), ("closed", "閉じる", "boolean")), "AddLightWeightPolyline"),
    "rectangle": OperationSpec("長方形", "2D・曲線", "curve", (("corner", "左下", "xy"), ("width", "幅", "length"), ("height", "高さ", "length")), "AddLightWeightPolyline"),
    "circle": OperationSpec("円", "2D・曲線", "curve", (("center", "中心", "xy"), ("radius", "半径", "length")), "AddCircle"),
    "arc": OperationSpec("円弧", "2D・曲線", "curve", (("center", "中心", "xy"), ("radius", "半径", "length"), ("start_deg", "始角", "angle"), ("end_deg", "終角", "angle")), "AddArc"),
    "ellipse": OperationSpec("楕円", "2D・曲線", "curve", (("center", "中心", "xy"), ("major_axis", "長軸ベクトル", "xy"), ("ratio", "短長軸比", "ratio")), "AddEllipse"),
    "text": OperationSpec("文字", "注記", "annotation", (("text", "内容", "text"), ("position", "位置", "xy"), ("height", "文字高", "length")), "AddText"),
    "dimension": OperationSpec("平行寸法", "寸法", "annotation", (("start", "始点", "xy"), ("end", "終点", "xy"), ("label_at", "寸法線位置", "xy")), "AddDimAligned"),
    "box": OperationSpec("直方体", "3D", "solid", (("center", "中心", "xyz"), ("size", "サイズ", "size")), "AddBox"),
    "cylinder": OperationSpec("円柱", "3D", "solid", (("center", "中心", "xyz"), ("radius", "半径", "length"), ("height", "高さ", "length")), "AddCylinder"),
    "sphere": OperationSpec("球", "3D", "solid", (("center", "中心", "xyz"), ("radius", "半径", "length")), "AddSphere"),
    "cone": OperationSpec("円錐", "3D", "solid", (("center", "中心", "xyz"), ("radius", "底面半径", "length"), ("height", "高さ", "length")), "AddCone"),
    "extrude": OperationSpec("押し出し", "3D", "solid", (("profile", "断面", "profile"), ("height", "高さ", "length")), "AddRegion, AddExtrudedSolid"),
    "difference": OperationSpec("差", "ブール演算", "solid", (("base", "母材", "ref"), ("tools", "工具", "refs")), "3DSolid.Boolean (acSubtraction)"),
    "union": OperationSpec("和", "ブール演算", "solid", (("solids", "立体", "refs"),), "3DSolid.Boolean (acUnion)"),
    "intersection": OperationSpec("積", "ブール演算", "solid", (("solids", "立体", "refs"),), "CheckInterference"),
    "instance": OperationSpec("配置", "組立", "solid", (("source", "部品", "ref"), ("translation", "移動", "xyz"), ("rotate_deg", "回転角", "angles")), "Rotate3D, Move"),
}

SPECS.update(EXTENDED_SPECS)

ALIASES = {
    "矩形": "rectangle", "折れ線": "polyline", "だ円": "ellipse",
    "押出": "extrude", "押出し": "extrude", "切削": "difference",
    "穴加工": "difference", "くり抜き": "difference", "差分": "difference",
    "合成": "union", "結合": "union", "共通部": "intersection",
    "インスタンス": "instance", "複製配置": "instance",
}
ALIASES.update(EXTENDED_ALIASES)

NAMES = {normalize(key): key for key in SPECS}
NAMES.update({normalize(spec.japanese): key for key, spec in SPECS.items()})
NAMES.update({normalize(alias): key for alias, key in ALIASES.items()})


@dataclass(frozen=True)
class Operation:
    id: str
    op: str
    params: dict
    layer: str


@dataclass(frozen=True)
class Program:
    operations: dict[str, Operation]
    outputs: tuple[str, ...]
    layers: dict[str, int]
    build_steps: int
    results: dict[str, str]

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for operation in self.operations.values():
            counts[operation.op] = counts.get(operation.op, 0) + 1
        return {
            "schema_version": 2, "units": "mm",
            "operation_count": len(self.operations), "output_count": len(self.outputs),
            "operations_by_type": counts, "build_steps": self.build_steps,
            "outputs": list(self.outputs),
        }


def catalog() -> dict:
    methods = sorted({item.split(" (")[0] for spec in SPECS.values() for item in spec.activex.split(", ")},
                     key=str.casefold)
    return {
        "schema_version": 2,
        "units": "mm",
        "angle_units": "deg",
        "api_method_count": len(methods),
        "api_methods": methods,
        "api_references": json.loads(files(__package__).joinpath("autodesk_api_links.json").read_text(encoding="utf-8")),
        "operations": [
            {"op": name, "japanese": spec.japanese, "category": spec.category,
             "result": spec.result, "activex": spec.activex,
             "aliases": [alias for alias, target in ALIASES.items() if target == name],
             "parameters": [{"key": key, "japanese": jp, "type": kind} for key, jp, kind in spec.fields]}
            for name, spec in SPECS.items()
        ],
    }


def _number(value, minimum=-MAX_COORD, maximum=MAX_COORD) -> float:
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise DrawingError(f"数値は {minimum}～{maximum} の範囲で指定してください。")
    return float(value)


def _tuple(value, length, element) -> tuple:
    if not isinstance(value, list) or len(value) != length:
        raise DrawingError(f"要素数{length}の配列で指定してください。")
    return tuple(element(item) for item in value)


def _identifier(value) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise DrawingError("IDは英字で始まる48文字以内の英数字・ハイフン・アンダースコアで指定してください。")
    return value


def xy(value) -> tuple[float, float]:
    return _tuple(value, 2, _number)


def _between(a, p, b) -> bool:
    return all(min(start, end) <= value <= max(start, end) for start, value, end in zip(a, p, b))


def _cross(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _intersects(a, b, c, d) -> bool:
    p, q, r, s = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    if (p < 0 < q or q < 0 < p) and (r < 0 < s or s < 0 < r):
        return True
    return ((p == 0 and _between(a, c, b)) or (q == 0 and _between(a, d, b))
            or (r == 0 and _between(c, a, d)) or (s == 0 and _between(c, b, d)))


def validate_polygon(points: tuple) -> None:
    edges = tuple(zip(points, points[1:] + points[:1]))
    area2 = sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)
    if len(points) < 3 or len(set(points)) != len(points) or abs(area2) < MIN_LENGTH ** 2:
        raise DrawingError("閉じた断面は3点以上の重複しない頂点と正の面積が必要です。")
    for ((i, (a, b)), (j, (c, d))) in combinations(enumerate(edges), 2):
        if i + 1 < j and (i, j) != (0, len(edges) - 1) and _intersects(a, b, c, d):
            raise DrawingError("閉じた断面が自己交差しています。")


def _value(value, kind):
    if kind == "xy":
        return xy(value)
    if kind == "xyz":
        return _tuple(value, 3, _number)
    if kind == "size":
        return _tuple(value, 3, lambda item: _number(item, MIN_LENGTH))
    if kind == "angles":
        return _tuple(value, 3, lambda item: _number(item, -360, 360))
    if kind == "length":
        return _number(value, MIN_LENGTH)
    if kind == "angle":
        return _number(value, -360, 360)
    if kind == "ratio":
        return _number(value, MIN_LENGTH, 1)
    if kind == "boolean" and type(value) is bool:
        return value
    if kind == "text" and isinstance(value, str) and 1 <= len(value.strip()) <= 256 and value.isprintable():
        return value
    if kind == "ref":
        return _identifier(value)
    if kind == "refs" and isinstance(value, list) and 1 <= len(value) <= 64:
        values = tuple(_identifier(item) for item in value)
        if len(set(values)) == len(values):
            return values
    if kind in ("profile", "points") and isinstance(value, list) and 2 <= len(value) <= MAX_VERTICES:
        points = tuple(xy(item) for item in value)
        if any(start == end for start, end in zip(points, points[1:])):
            raise DrawingError("隣接する頂点が重複しています。")
        if kind == "profile":
            validate_polygon(points)
        return points
    converted = convert(kind, value, _number, _tuple, xy, validate_polygon)
    if converted is not UNHANDLED:
        return converted
    raise DrawingError(f"値が {kind} の形式に合っていません。")


def references(operation: Operation) -> tuple[str, ...]:
    params = operation.params
    if "source" in params:
        return (params["source"],)
    if operation.op == "block_insert":
        return params["members"]
    if operation.op == "difference":
        return (params["base"], *params["tools"])
    return params.get("solids", ())


def _validate_geometry(operation: Operation) -> None:
    values = operation.params
    key = operation.op
    if key in ("line", "dimension") and values["start"] == values["end"]:
        raise DrawingError("始点と終点を異なる点にしてください。")
    if key == "dimension" and abs(_cross(values["start"], values["end"], values["label_at"])) < MIN_LENGTH ** 2:
        raise DrawingError("寸法線位置を計測線から離してください。")
    if key == "polyline" and values["closed"]:
        validate_polygon(values["vertices"])
    if key == "arc" and not MIN_LENGTH <= (values["end_deg"] - values["start_deg"]) % 360 <= 360 - MIN_LENGTH:
        raise DrawingError("円弧の始角・終角で0度より大きく360度未満の範囲を指定してください。")
    if key == "ellipse" and math.hypot(*values["major_axis"]) < MIN_LENGTH:
        raise DrawingError("長軸ベクトルの長さを正にしてください。")
    if key in ("union", "intersection") and len(values["solids"]) < 2:
        raise DrawingError("2つ以上の立体IDが必要です。")
    if key == "difference" and values["base"] in values["tools"]:
        raise DrawingError("母材を工具として指定できません。")


GROUP_OPS = {"offset", "explode", "rect_array", "polar_array"}
OFFSET_SOURCES = {"line", "polyline", "rectangle", "circle", "arc", "ellipse", "spline"}
EXPLODE_SOURCES = {"polyline", "rectangle", "polyline3d", "block_insert"}
NEEDS_SOLID = {"instance", "union", "difference", "intersection", "slice", "section"}


def _result_type(op, refs, operations, results):
    for ref in refs:
        if ref not in operations:
            raise DrawingError(f"{ref} は先に定義した操作IDである必要があります。")
        if op.op in NEEDS_SOLID and results[ref] != "solid":
            raise DrawingError(f"{ref} は先に定義した3D立体IDである必要があります。")
        if results[ref] == "group":
            raise DrawingError(f"{ref} は複数図形を出力するため、単一図形の入力には使用できません。")
        if op.op == "offset" and operations[ref].op not in OFFSET_SOURCES:
            raise DrawingError("オフセットは対応する曲線または2Dポリラインを指定してください。")
        if op.op == "explode" and operations[ref].op not in EXPLODE_SOURCES:
            raise DrawingError("分解はポリラインまたはブロック参照を指定してください。")
    result = SPECS[op.op].result
    return results[refs[0]] if result == "inherits" else result


def _workload(op):
    if op.op == "rect_array":
        return math.prod(op.params["counts"])
    if op.op == "polar_array":
        return op.params["count"]
    if op.op in {"offset", "explode"}:
        return MAX_VERTICES
    if op.op == "hatch":
        return 2 + len(op.params["holes"])
    return 1


def compile_program(data: dict) -> Program:
    required = {"schema_version", "units", "operations", "outputs"}
    if not isinstance(data, dict) or not required <= data.keys() <= required | {"layers"}:
        raise DrawingError("作図プログラムは schema_version、units、operations、outputs を指定してください。")
    if type(data["schema_version"]) is not int or data["schema_version"] != 2 or data["units"] != "mm":
        raise DrawingError("作図プログラムは schema_version 2、units mm で指定してください。")
    layer_data = data.get("layers", {})
    if not isinstance(layer_data, dict) or len(layer_data) > 64:
        raise DrawingError("レイヤーは64個以下の名前とACI色番号で指定してください。")
    layers = {}
    for name, color in layer_data.items():
        _identifier(name)
        if type(color) is not int or not 1 <= color <= 255 or name.upper() in layers:
            raise DrawingError("レイヤー名を重複させず、ACI色番号1～255を指定してください。")
        layers[name.upper()] = color
    rows, result = data["operations"], data["outputs"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_OPERATIONS or not isinstance(result, list) or not result:
        raise DrawingError("作図要素は512件以下、出力は1件以上にしてください。")
    outputs = tuple(_identifier(name) for name in result)
    if len(outputs) != len(set(outputs)):
        raise DrawingError("出力のIDは重複できません。")

    operations = {}
    depth, cost, results = {}, {}, {}
    for row in rows:
        if not isinstance(row, dict):
            raise DrawingError("各作図操作はJSONオブジェクトです。")
        identifier = _identifier(row.get("id"))
        if identifier in operations:
            raise DrawingError(f"作図IDが重複しています。{identifier}")
        key = row.get("op")
        if not isinstance(key, str) or key not in SPECS:
            raise DrawingError(f"{identifier} の操作が未登録です。")
        spec = SPECS[key]
        expected = {name for name, _, _ in spec.fields} | {"id", "op"}
        if not expected <= row.keys() <= expected | {"layer"}:
            raise DrawingError(f"{identifier} の必須項目は {', '.join(sorted(expected))} です。")
        layer = row.get("layer", "0")
        if not isinstance(layer, str) or layer.upper() not in {"0", *layers}:
            raise DrawingError(f"{identifier} のレイヤーが未登録です。")
        try:
            op = Operation(identifier, key, {name: _value(row[name], kind) for name, _, kind in spec.fields}, layer.upper())
            _validate_geometry(op)
            validate_extended(key, op.params, validate_polygon, _cross, _intersects)
            refs = references(op)
            results[identifier] = _result_type(op, refs, operations, results)
        except DrawingError as error:
            raise DrawingError(f"{identifier} ({key}) — {error}") from error
        depth[identifier] = 1 + max((depth[ref] for ref in refs), default=0)
        cost[identifier] = _workload(op) + sum(cost[ref] for ref in refs)
        if depth[identifier] > MAX_DEPTH or cost[identifier] > MAX_BUILD_STEPS:
            raise DrawingError(f"{identifier} の参照数・深さが上限を超えています。")
        operations[identifier] = op
    if any(name not in operations for name in outputs):
        raise DrawingError("定義されていない出力IDがあります。")
    build_steps = sum(cost[name] for name in outputs)
    if build_steps > MAX_BUILD_STEPS:
        raise DrawingError("出力で展開される作図操作数が上限を超えています。")
    return Program(operations, outputs, layers, build_steps, results)


def compile_script(text: str) -> dict:
    """Translate one registered command and JSON arguments per line."""
    if len(text) > 120_000:
        raise DrawingError("命令文は12万文字以下で指定してください。")
    data = {"schema_version": 2, "units": "mm", "layers": {}, "operations": [], "outputs": []}
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            verb, arg = line.split(maxsplit=1)
            if verb == "レイヤー":
                name, color = arg.split()
                if name.upper() in data["layers"]:
                    raise DrawingError("レイヤー名が重複しています。")
                data["layers"][name.upper()] = int(color)
            elif verb == "出力":
                data["outputs"].extend(arg.split())
            else:
                op = NAMES.get(normalize(verb))
                if op is None:
                    raise DrawingError(f"未登録の命令です。{verb}")
                raw = json.loads(arg, object_pairs_hook=_unique_keys)
                if not isinstance(raw, dict):
                    raise DrawingError("命令引数をJSONオブジェクトで指定してください。")
                jp_to_key = {"名前": "id", "レイヤー": "layer"}
                jp_to_key.update({jp: key for key, jp, _ in SPECS[op].fields})
                fields = {"op": op}
                for key, value in raw.items():
                    canonical = jp_to_key.get(key, key)
                    if canonical in fields:
                        raise DrawingError(f"項目が重複しています。{canonical}")
                    fields[canonical] = value
                data["operations"].append(fields)
        except (ValueError, RecursionError) as error:
            raise DrawingError(f"{line_no}行目 — {error}") from error
    compile_program(data)
    return data
