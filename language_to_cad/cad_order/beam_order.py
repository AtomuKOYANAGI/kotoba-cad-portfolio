"""Draft beam inputs from Japanese text using a local Ollama model."""

import json
import math
import re
import unicodedata
from collections.abc import Callable
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .beam_design import _workflow
from .drawing import DrawingError, _unique_keys
from .load_check import load_issues


DEFAULT_TIMEOUT = 600
# 下書きJSONは数百トークンで収まる。7Bが同じ文字列を出し続けて止まらない場合に備えて上限を置く。
MAX_OUTPUT_TOKENS = 2048

NUMBER = {"type": "number"}
STRING = {"type": "string"}


def _properties(fields: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": fields}


GRID = _properties({key: NUMBER for key in ("min", "max", "step")})
DRAFT = _properties({
    "length_mm": NUMBER,
    "load": _properties({"kind": {"type": "string", "enum": list(_workflow()["load_cases"])}, "total_force_n": NUMBER}),
    "material": _properties({
        "name": STRING, "youngs_modulus_mpa": NUMBER, "poisson_ratio": NUMBER, "density_kg_m3": NUMBER,
    }),
    "section": _properties({"width_mm": GRID, "height_mm": GRID}),
    "limits": _properties({"tip_deflection_mm": NUMBER, "bending_stress_mpa": NUMBER}),
})
QUESTION = _properties({
    "field": {"type": "string", "enum": ["length_mm", "load", "material.youngs_modulus_mpa", "other"]},
    "text": STRING,
})
QUESTION["required"] = ["field", "text"]
RESPONSE = _properties({"draft": DRAFT, "questions": {"type": "array", "items": QUESTION}})
RESPONSE["required"] = ["draft", "questions"]

PROMPT = """片持ち梁の注文文から、明記された設計条件を抽出してください。
材料名から物性値を推測したり、両端支持などを片持ち梁と解釈したりしないでください。
単位が明記され、変換が一意な量には、フィールド名に書かれた単位へ変換してください。
uniform_full_span の total_force_n は全長についての合力です。
分布荷重強度だけ指定され、長さから合力を一意に計算できない場合は質問してください。
tip_point は自由端の集中荷重です。荷重形式や位置が不明な場合は質問してください。
断面範囲や刻み、材料物性、許容値の不足・矛盾は日本語の questions に書いてください。
不明な項目は draft から省略してください。応力制約は明示された場合に記入してください。
205 GPa は 205000 MPa です。「全長に等分布する横荷重の合計は100 N」は
uniform_full_span の total_force_n=100 です。合力を指定された場合は荷重強度を質問する必要はありません。
質問は1項目ずつ field と日本語の text で返してください。指定以外の項目への質問は other を使ってください。
図面やコードを生成せず、指定のJSON構造で確認用の下書きを返してください。"""


_NUMBER = r"[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?"
_YOUNG_LABEL = r"ヤング(?:率|係数)"
_YOUNG = re.compile(
    rf"{_YOUNG_LABEL}\s*(?:は|[:=])?\s*(?P<value>{_NUMBER})\s*(?P<unit>[GM]Pa)"
    r"(?=\s*(?:[、。;\n]|(?:です|とします)(?:[。\n]|$)|$))",
    re.IGNORECASE,
)
_CLAUSE_START = r"(?:^|[。;\n])\s*"
_CLAUSE_END = r"(?=\s*(?:[。;\n]|$))"
_LENGTH_AMOUNT = rf"(?:は|が|[:=])?\s*(?P<value>{_NUMBER})\s*(?P<unit>mm|cm|m)(?![A-Za-z])"
_LENGTH_MENTION = re.compile(rf"(?:長さ|梁長|全長)\s*{_LENGTH_AMOUNT}", re.IGNORECASE)
_WALL_SENSOR_DISTANCE = re.compile(rf"壁から{_LENGTH_AMOUNT}", re.IGNORECASE)
_WALL_SENSOR_SUPPORT = re.compile(
    rf"壁から{_LENGTH_AMOUNT}\s*離れた位置に(?:置く|取り付ける|設置する)ための[^。;\n]*"
    r"支持部材(?:が(?:欲しい|必要)です|を(?:設計|製作)してください)(?=[。;\n]|$)",
    re.IGNORECASE,
)
_WALL_FIXED_FREE_TIP = re.compile(
    r"壁側の端(?:だけ|のみ)を完全(?:に)?固定し[、,]\s*反対側の自由端に"
    r"[^。;\n]*集中荷重[^。;\n]*(?:かかります|作用します)"
)
_BEAM_LENGTH = (
    re.compile(
        rf"{_CLAUSE_START}長さ\s*{_LENGTH_AMOUNT}\s*の(?:中実)?(?:矩形断面の)?片持ち梁"
        rf"(?:を(?:設計|製作)してください)?{_CLAUSE_END}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_CLAUSE_START}(?:片持ち)?梁の長さ\s*{_LENGTH_AMOUNT}\s*(?:です|とします)?{_CLAUSE_END}",
        re.IGNORECASE,
    ),
)
_UNIFORM_LOAD = (
    re.compile(
        rf"{_CLAUSE_START}全長に等分布する(?:横)?荷重の合計(?:は|[:=])?\s*(?P<value>{_NUMBER})\s*N"
        rf"(?:です|とします)?{_CLAUSE_END}"
    ),
    re.compile(
        rf"{_CLAUSE_START}全長に合計\s*(?P<value>{_NUMBER})\s*N\s*の等分布(?:横)?荷重をかけます{_CLAUSE_END}"
    ),
)


def _explicit_conditions(order: str) -> dict:
    text = unicodedata.normalize("NFKC", order)
    result = {}
    if len(_LENGTH_MENTION.findall(text)) == 1:
        for pattern in _BEAM_LENGTH:
            match = pattern.search(text)
            if match:
                factor = {"mm": 1, "cm": 10, "m": 1000}[match["unit"].casefold()]
                millimeters = float(match["value"].replace(",", "")) * factor
                if math.isfinite(millimeters) and millimeters > 0:
                    result["length_mm"] = millimeters
                break
    match = _YOUNG.search(text)
    if match and len(re.findall(_YOUNG_LABEL, text)) == 1:
        value = float(match["value"].replace(",", ""))
        mpa = value * (1000 if match["unit"].casefold() == "gpa" else 1)
        if math.isfinite(mpa) and mpa > 0:
            result["material.youngs_modulus_mpa"] = mpa
    # Accept complete, affirmative full-span load clauses with a total in N.
    # Alternate load cases and ambiguous loads are left for review.
    force_mentions = re.findall(r"[0-9]\s*[kM]?N(?![A-Za-z0-9])", text)
    if len(force_mentions) == 1 and len(re.findall(r"等分布|集中荷重|点荷重", text)) == 1 and not load_issues(order, {}):
        for pattern in _UNIFORM_LOAD:
            match = pattern.search(text)
            if match:
                force = float(match["value"].replace(",", ""))
                if math.isfinite(force) and force > 0:
                    result["load"] = {"kind": "uniform_full_span", "total_force_n": force}
                break
    return result


def _wall_sensor_span(order: str) -> dict | None:
    """Use the stated wall offset as the span for the described free-tip support."""
    text = unicodedata.normalize("NFKC", order)
    if _LENGTH_MENTION.search(text) or len(list(_WALL_SENSOR_DISTANCE.finditer(text))) != 1:
        return None
    match = _WALL_SENSOR_SUPPORT.search(text)
    if match is None or _WALL_FIXED_FREE_TIP.search(text) is None:
        return None
    factor = {"mm": 1, "cm": 10, "m": 1000}[match["unit"].casefold()]
    length_mm = float(match["value"].replace(",", "")) * factor
    if not math.isfinite(length_mm) or length_mm <= 0:
        return None
    return {
        "length_mm": length_mm, "evidence": match.group(),
        "interpretation": "壁からセンサー設置位置までの距離を、固定端から自由端までの長さとして使用",
    }


def _check_shape(value, schema: dict, path: str) -> None:
    kind = schema["type"]
    if kind == "object" and isinstance(value, dict):
        properties = schema["properties"]
        if value.keys() <= properties.keys() and set(schema.get("required", [])) <= value.keys():
            for key, item in value.items():
                _check_shape(item, properties[key], f"{path}.{key}")
            return
    if kind == "array" and isinstance(value, list):
        for index, item in enumerate(value):
            _check_shape(item, schema["items"], f"{path}[{index}]")
        return
    if kind == "number" and (type(value) is int or (type(value) is float and math.isfinite(value))):
        return
    if kind == "string" and isinstance(value, str) and value in schema.get("enum", [value]):
        return
    raise DrawingError(f"LLMの応答の項目が不正です。{path}")


def _missing(value: dict, schema: dict, path: str = "") -> list[str]:
    result = []
    for key, field in schema["properties"].items():
        if key == "bending_stress_mpa":
            continue
        name = f"{path}.{key}" if path else key
        if key not in value:
            result.append(name)
        elif field["type"] == "object":
            result.extend(_missing(value[key], field, name))
    return result


def _reject_constant(value: str):
    raise DrawingError(f"ローカルLLMの応答に有限でない数値があります。{value}")


def _receive_draft(
    request: Request, timeout: int, progress: Callable[[str], None] | None,
) -> str:
    parts = []
    started = last_update = monotonic()
    first_packet = True
    if progress:
        progress("Ollamaに依頼しました。モデルの読み込みと注文文の処理を待っています。")
    try:
        with urlopen(request, timeout=timeout) as response:
            for line in response:
                if not line.strip():
                    continue
                packet = json.loads(line)
                if "error" in packet:
                    raise DrawingError(f"Ollamaが生成を中断しました。{packet['error']}")
                content = packet["message"]["content"]
                if not isinstance(content, str):
                    raise TypeError("Expected a string in message.content")
                parts.append(content)
                now = monotonic()
                if progress and (first_packet or now - last_update >= 15):
                    progress(f"Ollamaの応答を受信中（開始から {now - started:.0f} 秒）。")
                    last_update = now
                first_packet = False
                if packet["done"] is True:
                    if packet.get("done_reason") == "length":
                        raise DrawingError("Ollamaの応答が生成上限で打ち切られました。")
                    return "".join(parts)
    except HTTPError as error:
        raise DrawingError(f"OllamaがHTTPエラー {error.code} を返しました。") from error
    except URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise DrawingError(f"Ollamaから {timeout} 秒以内に応答がありませんでした。") from error
        raise DrawingError(f"このPCのOllamaに接続できませんでした。{error}") from error
    except TimeoutError as error:
        state = "最初の応答" if first_packet else "次の応答"
        raise DrawingError(f"Ollamaから {timeout} 秒以内に{state}がありませんでした。") from error
    except HTTPException as error:
        raise DrawingError("Ollamaとの通信が応答完了前に切断されました。") from error
    except (UnicodeError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise DrawingError("Ollamaの応答を読み取れませんでした。") from error
    raise DrawingError("Ollamaの応答が完了前に途切れました。")


def draft_beam_order(
    order: str, model: str, *,
    timeout: int = DEFAULT_TIMEOUT, progress: Callable[[str], None] | None = None,
) -> dict:
    if not order.strip() or not model.strip():
        raise DrawingError("注文文とOllamaのモデル名を指定してください。")
    if timeout <= 0:
        raise DrawingError("応答待ちの秒数は1以上を指定してください。")
    explicit = _explicit_conditions(order)
    prompt = PROMPT
    if explicit:
        prompt += "\n原文で明示され、単位を換算済みの条件はこちらです。"
        prompt += json.dumps(explicit, ensure_ascii=False, allow_nan=False)
        prompt += "\nこれらの項目は修正や聞き返しが不要です。"
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": order}],
        "stream": True,
        "format": RESPONSE,
        "options": {"temperature": 0, "num_predict": MAX_OUTPUT_TOKENS},
    }
    request = Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    message = _receive_draft(request, timeout, progress)
    try:
        result = json.loads(message, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    except json.JSONDecodeError as error:
        raise DrawingError("ローカルLLMの応答から下書きを読み取れませんでした。") from error
    _check_shape(result, RESPONSE, "response")
    draft = result["draft"]
    for field in ("length_mm", "load"):
        if field in explicit:
            draft[field] = explicit[field]
    if "material.youngs_modulus_mpa" in explicit:
        draft.setdefault("material", {})["youngs_modulus_mpa"] = explicit["material.youngs_modulus_mpa"]
    questions = [question["text"] for question in result["questions"] if question["field"] not in explicit]
    return {
        "status": "review_required", "draft": {"spec_version": 1, **draft},
        "missing_fields": _missing(draft, DRAFT),
        "questions": [*questions, *load_issues(order, draft)],
    }
