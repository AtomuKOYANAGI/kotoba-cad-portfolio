"""Collect explicit answers for an interactive design order."""

import json
from pathlib import Path
import unicodedata

from .drawing import DrawingError, _unique_keys
from .robot_order import LABELS, inspect_order
from .robot_task import RobotCatalog, _scalar, _vec


TASK_FIELDS = {
    "pick_mm": ("", "アーム台座を原点とした X,Y,Z 座標をmmで入力してください。例 260,-120,170"),
    "place_mm": ("", "同じ座標系で X,Y,Z 座標をmmで入力してください。例 260,120,170"),
    "mass_kg": ("payload", "kgで入力してください。例 0.5"),
    "size_mm": ("payload", "X,Y,Z の順にmmで入力してください。例 30,26,20"),
}


class DialogStopped(Exception):
    """The user ended the clarification before an answer was available."""


class OrderDialog:
    def __init__(self, ask):
        self.ask = ask
        self.exchanges = []
        self.supplements = []

    def reply(self, question):
        answer = (self.ask(question) or "").strip()
        if not answer:
            raise DialogStopped(question)
        self.exchanges.append({"question": question, "answer": answer})
        return answer

    def supplement(self, questions):
        lines = "\n".join(f"- {question}" for question in dict.fromkeys(questions))
        answer = self.reply(f"設計条件を確認してください。\n{lines}\n数値には項目名と単位を付けて入力してください。")
        self.supplements.append(self.exchanges[-1])
        return answer

    def _configuration(self, question, validate):
        while True:
            answer = self.reply(question)
            path = Path(answer.strip('"'))
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_keys)
                validate(data)
            except (OSError, ValueError) as error:
                question = f"設定ファイルを読み込めませんでした。{error}\nJSONのパスを入力してください。"
            else:
                return data

    def _robot_value(self, field, instructions):
        question = f"{LABELS[field]}は？ {instructions}"
        unit = "kg" if field == "mass_kg" else "mm"
        while True:
            answer = unicodedata.normalize("NFKC", self.reply(question)).strip()
            normalized = answer if answer.endswith(unit) else f"{answer} {unit}"
            parsed, _ = inspect_order(f"{LABELS[field]}は{normalized}")
            if field not in parsed:
                question = f"入力形式を確認してください。{LABELS[field]}は？ {instructions}"
                continue
            value = parsed[field]
            try:
                if field == "mass_kg":
                    _scalar(value, LABELS[field], 0.001, 1000)
                else:
                    _vec(value, LABELS[field], positive=field == "size_mm")
            except DrawingError as error:
                question = f"{error}\n{LABELS[field]}は？ {instructions}"
                continue
            return value

    def robot_inputs(self, order, installation, parts):
        if installation is None:
            installation = self._configuration(
                "台座・関節可動域・障害物などを記録した設置条件JSONのパスを入力してください。",
                _installation_fields,
            )
        if parts is None:
            parts = self._configuration("確認済みのアーム部品カタログJSONのパスを入力してください。", RobotCatalog.load)

        job, _ = inspect_order(order)
        task = _installation_fields(installation)
        for field, (parent, instructions) in TASK_FIELDS.items():
            fields = task[parent] if parent else task
            if field not in fields:
                fields[field] = job[field] if field in job else self._robot_value(field, instructions)
        return task, parts


def _installation_fields(data):
    if not isinstance(data, dict) or not isinstance(data.get("payload", {}), dict):
        raise DrawingError("設置条件とpayloadはJSONオブジェクトで指定してください。")
    for name in ("task_version", "fixture", "joint_limits_deg", "design_factor"):
        if name not in data:
            raise DrawingError(f"設置条件JSONに {name} を指定してください。")
    return {**data, "payload": dict(data.get("payload", {}))}
