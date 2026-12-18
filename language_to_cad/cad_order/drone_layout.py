"""Build and check a geometric layout for an X-frame quadrotor concept."""

from math import cos, floor, hypot, isfinite, radians, sin
import re
import unicodedata

from .drawing import DrawingError
from .program import compile_program


WORKFLOW = "quadrotor_x_layout"
ORDER = re.compile(
    r"(?:4ローター(?:X型)?の)?(?:ドローン|クアッドコプター)"
    r"(?:を(?:作って|造って|(?:設計|製作|試作|作成)して)|の(?:概念図|レイアウト)を作って)"
    r"(?:ください)?[。.!！]?",
    re.IGNORECASE,
)
SCOPE = "4ローターX型の概念配置。プロペラを含む外幅と、平面上のプロペラ同士・中央部とのすき間を評価。"
DEMO_DIMENSIONS = (300, 100, 70, 60, 24)
DECK_MARGIN = 5
ROTOR_GAP = 6
DECK_GAP = 5
PITCH_STEP = 5


def supports_layout(report, order):
    evaluation = report.get("evaluation") if isinstance(report, dict) else None
    return (isinstance(evaluation, dict) and evaluation.get("status") == "concept_only"
            and isinstance(order, str) and bool(ORDER.fullmatch(unicodedata.normalize("NFKC", order).strip())))


def _dimensions(answer):
    if answer in {"デモ寸法で", "デモ寸法"}:
        return DEMO_DIMENSIONS
    parts = [item.strip().removesuffix("mm").strip() for item in re.split(r"[,、]", answer.casefold())]
    if len(parts) != 5:
        raise DrawingError("最大幅・プロペラ径・中央機器の長さ、幅、高さの5個を入力してください。")
    try:
        result = tuple(float(item) for item in parts)
    except ValueError as error:
        raise DrawingError("寸法にはmmの数値を入力してください。") from error
    if not all(isfinite(value) and 1 <= value <= 2000 for value in result):
        raise DrawingError("各寸法には1〜2000 mmを指定してください。")
    return result


def _drawing(pitch, diameter, deck, equipment):
    operations, outputs = [], []

    def add(identifier, op, layer=None, **params):
        if layer is not None:
            outputs.append(identifier)
            params["layer"] = layer
        operations.append({"id": identifier, "op": op, **params})

    deck_height, motor_height = 5, 14
    rotor_z = deck_height + motor_height
    radius = diameter / 2
    motor_radius = min(12, diameter / 8)
    half_pitch = pitch / 2
    angles = [radians(step * 7.5) for step in range(48)]
    add("deck", "box", "FRAME", center=[0, 0, deck_height / 2], size=[*deck, deck_height])
    add("equipment", "box", "EQUIPMENT", center=[0, 0, deck_height + equipment[2] / 2], size=list(equipment))
    root = min(deck) / 2 - min(3, motor_radius)
    arm_length = hypot(half_pitch - root, half_pitch - root)
    add("arm_blank", "box", center=[0, 0, 0], size=[arm_length, motor_radius * 1.5, deck_height])
    for index, (sx, sy, yaw) in enumerate(((1, 1, 45), (-1, 1, 135), (-1, -1, -135), (1, -1, -45)), 1):
        x, y = sx * half_pitch, sy * half_pitch
        add(f"arm_{index}", "instance", "FRAME", source="arm_blank",
            translation=[(x + sx * root) / 2, (y + sy * root) / 2, deck_height / 2], rotate_deg=[0, 0, yaw])
        add(f"mount_{index}", "cylinder", "FRAME", center=[x, y, deck_height / 2],
            radius=motor_radius, height=deck_height)
        add(f"motor_{index}", "cylinder", "MOTOR_ENVELOPES", center=[x, y, deck_height + motor_height / 2],
            radius=motor_radius, height=motor_height)
        add(f"sweep_{index}", "polyline3d", "ROTOR_SWEEPS", closed=True,
            vertices=[[x + radius * cos(angle), y + radius * sin(angle), rotor_z] for angle in angles])
    data = {"schema_version": 2, "units": "mm", "operations": operations, "outputs": outputs,
            "layers": {"FRAME": 8, "EQUIPMENT": 151, "MOTOR_ENVELOPES": 30, "ROTOR_SWEEPS": 4}}
    compile_program(data)
    return data


def _evaluate(dimensions):
    max_span, diameter, *equipment = dimensions
    deck = [size + 2 * DECK_MARGIN for size in equipment[:2]]
    if max(deck) > max_span:
        raise DrawingError("中央機器とその周囲の余白が機体の最大幅に収まりません。")
    for pitch in range(PITCH_STEP, floor(max_span - diameter) + 1, PITCH_STEP):
        propeller_gap = pitch - diameter
        # The distance from a rotor center to the nearest point on the rectangular deck.
        body_gap = hypot(*(max((pitch - size) / 2, 0) for size in deck)) - diameter / 2
        if propeller_gap < ROTOR_GAP or body_gap < DECK_GAP:
            continue
        layout = {"workflow": WORKFLOW, "scope": SCOPE, "max_span_mm": max_span,
                  "propeller_diameter_mm": diameter, "equipment_size_mm": equipment, "deck_size_mm": deck,
                  "motor_pitch_mm": pitch, "overall_span_mm": max(pitch + diameter, *deck)}
        findings = [
            {"id": "drone_span", "value_mm": layout["overall_span_mm"], "maximum_mm": max_span},
            {"id": "drone_rotor_gap", "value_mm": propeller_gap, "minimum_mm": ROTOR_GAP},
            {"id": "drone_deck_gap", "value_mm": body_gap, "minimum_mm": DECK_GAP},
        ]
        evaluation = {"status": "pass", "findings": findings, "candidate": layout,
                      "drawings": {"initial": _drawing(pitch, diameter, deck, equipment)}}
        return evaluation, layout
    raise DrawingError(
        f"その最大幅では、プロペラ同士 {ROTOR_GAP} mm・中央部との間 {DECK_GAP} mm の余白を確保できません。"
    )


def prepare_layout(report, read, display):
    """Collect dimensions and preview a passing layout before the caller asks for consent."""
    display("DWG用に4ローターX型の概念配置を作ります。")
    display("評価範囲は平面上の外幅とすき間です。飛行性能や強度の検証は別途必要です。")
    prompt = ("最大幅、プロペラ径、中央機器の長さ・幅・高さをmmで入力してください。\n"
              "例 300,100,70,60,24。テストなら「デモ寸法で」。空欄で作図を中止します。")
    while True:
        display(prompt)
        answer = unicodedata.normalize("NFKC", read() or "").strip().rstrip("。")
        if not answer:
            return None
        try:
            evaluation, layout = _evaluate(_dimensions(answer))
        except DrawingError as error:
            display(str(error))
        else:
            span, gap, body_gap = (item["value_mm"] for item in evaluation["findings"])
            equipment = " × ".join(f"{size:g}" for size in layout["equipment_size_mm"])
            display(f"配置チェック [pass] 外幅 {span:g} / 上限 {layout['max_span_mm']:g} mm、"
                    f"プロペラ径 {layout['propeller_diameter_mm']:g} mm、中央機器 {equipment} mm")
            display(f"すき間はプロペラ同士 {gap:g} mm、中央部との間 {body_gap:.1f} mmです。")
            return {**report, "status": "review_ready", "evaluation": evaluation,
                    "drone_layout": layout, "concept_evaluation": report["evaluation"]}
