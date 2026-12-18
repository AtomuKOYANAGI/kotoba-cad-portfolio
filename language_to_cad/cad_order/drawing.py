"""登録済みの注文テンプレートを版付きJSONと2D形状に変換する。"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from importlib.resources import files
import json
import re
from typing import Callable

from .language import Analysis, Token


LENGTH_MM = {
    "mm": Decimal("1"),
    "cm": Decimal("10"),
    "m": Decimal("1000"),
    "μm": Decimal("0.001"),
    "in": Decimal("25.4"),
}
MIN_LENGTH_MM = Decimal("0.000001")
MAX_LENGTH_MM = Decimal("1000000")
SCHEMA_VERSION = 1
TEMPLATE_TEXT = files(__package__).joinpath("templates.json").read_text(encoding="utf-8")


class DrawingError(ValueError):
    """解釈できない、またはそのまま作図できない注文。"""


@dataclass(frozen=True)
class Circle:
    center: tuple[float, float]
    radius: float


@dataclass(frozen=True)
class Polyline:
    vertices: tuple[tuple[float, float], ...]


Entity = Circle | Polyline


def _length_mm(token: Token, label: str) -> float:
    if token.unit not in LENGTH_MM:
        raise DrawingError(f"{label}の長さの単位を明示してください（例 10mm）。")
    try:
        value = Decimal(token.number) * LENGTH_MM[token.unit]
    except InvalidOperation as error:
        raise DrawingError(f"{label}の数値を確認してください。") from error
    if not MIN_LENGTH_MM <= value <= MAX_LENGTH_MM:
        raise DrawingError(f"{label}は{MIN_LENGTH_MM}～{MAX_LENGTH_MM}mmで指定してください。")
    return float(value)


def _catalog() -> tuple[tuple[dict, tuple[re.Pattern, ...]], ...]:
    suffix = r"(?:を(?:描いて|描く|作って|作る|作図して|作成して))?(?:ください)?[。.]?"
    return tuple(
        (row, tuple(re.compile(pattern.replace("@", r"<[0-9]+>") + suffix)
                    for pattern in row["patterns"]))
        for row in json.loads(TEMPLATE_TEXT)
    )


CATALOG = _catalog()


def compile_order(analysis: Analysis) -> dict:
    quantities: list[Token] = []
    parts: list[str] = []
    for token in analysis.tokens:
        if token.kind == "quantity":
            parts.append(f"<{len(quantities)}>")
            quantities.append(token)
        else:
            parts.append(token.canonical or token.text)
    canonical_text = "".join(parts)
    for template, patterns in CATALOG:
        for pattern in patterns:
            match = pattern.fullmatch(canonical_text)
            if not match:
                continue
            params = {
                name: _length_mm(quantities[int(match[name][1:-1])], label)
                for name, label in template["parameters"].items()
            }
            if template["id"] == "circle_at_origin":
                divisor = 2 if match["size_type"] == "直径" else 1
                params["radius"] = params.pop("size") / divisor
            drawing = {
                "schema_version": SCHEMA_VERSION,
                "units": "mm",
                "template": template["id"],
                "parameters": params,
            }
            build_entities(drawing)
            return drawing
    raise DrawingError("注文を作図テンプレートに照合できません。語彙候補と作図例を確認してください。")


def _rectangle(width: float, height: float) -> Polyline:
    return Polyline(((0.0, 0.0), (width, 0.0), (width, height), (0.0, height)))


def _circle_drawing(radius: float) -> tuple[Entity, ...]:
    return (Circle((0.0, 0.0), radius),)


def _rectangle_drawing(width: float, height: float) -> tuple[Entity, ...]:
    return (_rectangle(width, height),)


def _four_hole_plate(width: float, height: float, diameter: float, inset: float) -> tuple[Entity, ...]:
    radius = diameter / 2
    if inset <= radius:
        raise DrawingError("穴が外形に接するか、外形からはみ出します。端から穴中心までの距離を見直してください。")
    if min(width, height) - 2 * inset <= diameter:
        raise DrawingError("四隅の穴が接するか重なります。外形、穴径、または穴の位置を見直してください。")
    centers = ((inset, inset), (width - inset, inset),
               (width - inset, height - inset), (inset, height - inset))
    return (_rectangle(width, height), *(Circle(center, radius) for center in centers))


BUILDERS: dict[str, tuple[tuple[str, ...], Callable[..., tuple[Entity, ...]]]] = {
    "circle_at_origin": (("radius",), _circle_drawing),
    "rectangle_at_origin": (("width", "height"), _rectangle_drawing),
    "four_hole_plate_at_origin": (("width", "height", "diameter", "inset"), _four_hole_plate),
}


def build_entities(drawing: dict) -> tuple[Entity, ...]:
    required = {"schema_version", "units", "template", "parameters"}
    if not isinstance(drawing, dict) or drawing.keys() != required:
        raise DrawingError("作図JSONにはschema_version、units、template、parametersが必要です。")
    if type(drawing["schema_version"]) is not int or drawing["schema_version"] != SCHEMA_VERSION:
        raise DrawingError("対応する作図JSONのschema_versionは1です。")
    if drawing["units"] != "mm":
        raise DrawingError("作図JSONのunitsはmmで指定してください。")
    template = drawing["template"]
    if not isinstance(template, str) or template not in BUILDERS:
        raise DrawingError("未登録の作図テンプレートです。")
    names, create = BUILDERS[template]
    params = drawing["parameters"]
    if not isinstance(params, dict) or params.keys() != set(names):
        raise DrawingError(f"{template} のパラメータは {', '.join(names)} です。")
    for name, value in params.items():
        if type(value) not in (int, float) or not float(MIN_LENGTH_MM) <= value <= float(MAX_LENGTH_MM):
            raise DrawingError(f"{name} は {MIN_LENGTH_MM}～{MAX_LENGTH_MM} の数値で指定してください。")
    return create(**params)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DrawingError(f"重複したJSONキーです。{key}")
        result[key] = value
    return result


def decode_drawing(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_unique_keys)
    except (json.JSONDecodeError, RecursionError) as error:
        raise DrawingError("作図JSONが読み取れません。") from error
    version = value.get("schema_version") if isinstance(value, dict) else None
    if version == 3:
        from .com_program import compile_com_program

        compile_com_program(value)
    elif version == 2:
        from .program import compile_program

        compile_program(value)
    else:
        build_entities(value)
    return value
