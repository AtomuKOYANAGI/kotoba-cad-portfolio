"""Version 3 JSON for local, explicit ActiveX automation."""

from dataclasses import dataclass
import json
import math
import re
import unicodedata

from .com_catalog import JP_METHODS, LIBRARIES, method_entry, select_interfaces
from .drawing import DrawingError, _unique_keys

ROOTS = frozenset(("app", "document", "model_space", "paper_space"))
ACTIONS = {"呼出": "call", "取得": "get", "設定": "put", "参照設定": "putref", "型確認": "inspect"}
ACTIONS_EN = frozenset(ACTIONS.values())
# Names used by AutoCAD or VBA as variants. The numeric constants are resolved by pywin32.
VARIANTS = frozenset((
    "I1", "UI1", "I2", "UI2", "I4", "UI4", "I8", "UI8", "INT", "UINT", "R4", "R8",
    "BOOL", "BSTR", "CY", "DATE", "DECIMAL", "DISPATCH", "UNKNOWN", "VARIANT", "ERROR",
    "EMPTY", "NULL",
))
STEP_KEYS = {"op", "target", "member", "args", "result", "library", "interface"}
JP_KEYS = {
    "対象": "target", "メソッド": "member", "プロパティ": "member", "メンバー": "member",
    "引数": "args", "結果": "result", "ライブラリ": "library", "インターフェース": "interface",
}
JP_ROOTS = {"アプリ": "app", "図面": "document", "モデル空間": "model_space", "ペーパー空間": "paper_space"}



@dataclass(frozen=True)
class Step:
    op: str
    target: str
    member: str
    args: list
    result: str | None
    interface: str | None


@dataclass(frozen=True)
class ComProgram:
    steps: tuple[Step, ...]
    objects: dict[str, str]

    def summary(self) -> dict:
        return {
            "schema_version": 3,
            "valid": True,
            "step_count": len(self.steps),
            "methods": sorted({step.member for step in self.steps if step.op == "call"}, key=str.casefold),
        }


def _identifier(value, context: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise DrawingError(f"{context}には英字で始まる英数字または下線を使用してください。")
    return value


def _validate_value(value, prior: set[str], outputs: list[str]) -> None:
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DrawingError("引数には有限な数値を指定してください。")
        return
    if isinstance(value, list):
        for item in value:
            _validate_value(item, prior, outputs)
        return
    if not isinstance(value, dict):
        raise DrawingError("ActiveX引数に使えないデータ型です。")
    if "$ref" in value and set(value) <= {"$ref", "index"}:
        ref = _identifier(value["$ref"], "参照ID")
        if ref not in prior:
            raise DrawingError(f"未定義の参照IDです。{ref}")
        indices = value.get("index", [])
        if not isinstance(indices, list) or any(type(i) is not int or i < 0 for i in indices):
            raise DrawingError("index は0以上の整数の配列で指定してください。")
        return
    if value == {"$missing": True} and value["$missing"] is True:
        return
    if "$variant" in value and set(value) <= {"$variant", "value", "out"} and "value" in value:
        variant = value["$variant"]
        if not isinstance(variant, str):
            raise DrawingError("$variant は型名で指定してください。")
        names = variant.split("|")
        if names[-1] not in VARIANTS or names[:-1] not in ([], ["ARRAY"], ["BYREF"], ["BYREF", "ARRAY"]):
            raise DrawingError(f"VARIANT型が無効です。{variant}")
        if "ARRAY" in names and not isinstance(value["value"], (list, dict)):
            raise DrawingError("ARRAY型のvalueには配列または配列への参照が必要です。")
        if "out" in value:
            if "BYREF" not in names:
                raise DrawingError("out にはBYREFの指定が必要です。")
            outputs.append(_identifier(value["out"], "出力ID"))
        before = len(outputs)
        _validate_value(value["value"], prior, outputs)
        if len(outputs) != before:
            raise DrawingError("別のVARIANTの内側でoutは指定できません。")
        return
    raise DrawingError("引数のオブジェクトは $ref、$missing または $variant で指定してください。")


def compile_com_program(data: dict) -> ComProgram:
    if not isinstance(data, dict) or not {"schema_version", "steps"} <= data.keys() or data.keys() - {"schema_version", "steps", "objects"}:
        raise DrawingError("ActiveX JSONにはschema_versionとsteps、必要に応じてobjectsを指定してください。")
    if type(data["schema_version"]) is not int or data["schema_version"] != 3:
        raise DrawingError("ActiveX JSONのschema_versionは3です。")
    if not isinstance(data["steps"], list) or not data["steps"]:
        raise DrawingError("stepsには1件以上のActiveX操作が必要です。")
    objects = data.get("objects", {})
    if not isinstance(objects, dict):
        raise DrawingError("objectsには参照IDとCOM ProgIDの組み合わせを指定してください。")
    for name, progid in objects.items():
        _identifier(name, "COMオブジェクトの参照ID")
        if name in ROOTS or not isinstance(progid, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+", progid):
            raise DrawingError(f"COMオブジェクトの参照IDまたはProgIDが無効です。{name}")
    prior = set(ROOTS).union(objects)
    steps = []
    for position, raw in enumerate(data["steps"], 1):
        try:
            if not isinstance(raw, dict) or raw.keys() - STEP_KEYS or not {"op", "target", "member"} <= raw.keys():
                raise DrawingError("各操作にはop、target、memberを指定してください。")
            op = raw["op"]
            if not isinstance(op, str) or op not in ACTIONS_EN:
                raise DrawingError("opはcall、get、put、putref、inspectから指定してください。")
            target = _identifier(raw["target"], "対象ID")
            if target not in prior:
                raise DrawingError(f"未定義の対象IDです。{target}")
            member = _identifier(raw["member"], "メンバー名")
            interface = _identifier(raw["interface"], "インターフェース名") if "interface" in raw else None
            library = raw.get("library")
            if "library" in raw and library not in LIBRARIES:
                raise DrawingError("ライブラリ名が無効です。")
            if op == "call":
                entry = method_entry(member)
                variants = select_interfaces(entry, library, interface)
                if not variants:
                    raise DrawingError(f"カタログに指定されたライブラリまたは対象の組み合わせがありません。{member}")
                member = variants[0].get("member", entry["name"])
            elif library is not None:
                raise DrawingError("libraryはcallで指定してください。")
            args = raw.get("args", [])
            if not isinstance(args, list) or (op in {"put", "putref"} and not args) or (op == "inspect" and args):
                raise DrawingError("argsには操作に対応する引数配列を指定してください。")
            result = _identifier(raw["result"], "結果ID") if "result" in raw else None
            if result and op in {"put", "putref"}:
                raise DrawingError("プロパティ設定にresultは指定できません。")
            outputs = [result] if result else []
            _validate_value(args, prior, outputs)
            if len(outputs) != len(set(outputs)) or prior.intersection(outputs):
                raise DrawingError("結果または出力のIDが重複しています。")
            steps.append(Step(op, target, member, args, result, interface))
            prior.update(outputs)
        except DrawingError as error:
            raise DrawingError(f"ActiveX操作 {position}。{error}") from error
    return ComProgram(tuple(steps), dict(objects))


def compile_com_script(text: str) -> dict:
    steps = []
    for number, original in enumerate(text.splitlines(), 1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        try:
            verb, _, payload = line.partition("{")
            op = ACTIONS.get(unicodedata.normalize("NFKC", verb.strip()))
            if op is None or not payload:
                raise DrawingError("呼出、取得、設定、参照設定、型確認に続けてJSONを指定してください。")
            arguments = json.loads("{" + payload, object_pairs_hook=_unique_keys)
            step = {"op": op}
            for key, value in arguments.items():
                normalized = JP_KEYS.get(key, key)
                if normalized in step:
                    raise DrawingError(f"キーが重複しています。{key}")
                if isinstance(value, str):
                    value = {
                        "target": JP_ROOTS, "member": JP_METHODS if op == "call" else {},
                    }.get(normalized, {}).get(value, value)
                step[normalized] = value
            steps.append(step)
        except ValueError as error:
            raise DrawingError(f"ActiveX命令の行 {number}。{error}") from error
    data = {"schema_version": 3, "steps": steps}
    compile_com_program(data)
    return data
