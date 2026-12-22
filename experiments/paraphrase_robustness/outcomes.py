"""groq-beam の1回の実行を、どの段階まで進んだか・なぜ止まったかに分けて記録する。

アプリのコードは使わない。確かめていない段階は None（未確認）とし、成功に数えない。
"""

import re

# 確認事項の文 → 止まった理由の区分。1つの文が複数の区分に当たることもある。
REASONS = (
    ("load", r"load|荷重|の力|おもり|モーメント"),
    ("support", r"支持条件|両端|単純支持|support"),
    ("material", r"material|材料|ヤング率|ポアソン|密度"),
    ("section", r"section|探索範囲|刻み|断面"),
    ("limits", r"limits|たわみ|曲げ応力|許容"),
    ("length", r"length_mm|梁の全長|梁長|長さ"),
    ("workflow", r"該当するか確認|検索結果が必要|計算方法|作図方法"),
)


def stop_reasons(questions: list[str]) -> list[str]:
    found = {name for name, pattern in REASONS for text in questions if re.search(pattern, text, re.I)}
    return sorted(found) or (["other"] if questions else [])


def reason_matches(expected: str | None, questions: list[str]) -> bool | None:
    """止まるべき問で、期待した理由（cases.json の expected_question）が確認事項に含まれるか。"""
    if not expected:
        return None
    return set(expected.split("/")) <= set(stop_reasons(questions))


def classify_error(message: str) -> str:
    if re.search(r"利用上限", message):
        return "rate_limited"
    if re.search(r"通信に失敗|制限時間|HTTP|認証|アクセスが拒否|再試行回数", message):
        return "communication_failed"
    if re.search(r"送信を取り消し|送信しません|送る文がありません", message):
        return "blocked_before_send"
    return "other_error"


def stages(*, status: str | None, conditions_ok: bool | None, section_ok: bool | None,
           drawing_json: bool, dwg_saved: bool | None = None, dwg_measured: bool | None = None) -> dict:
    return {
        "plan_received": status is not None,
        "stopped_for_review": status == "review_required",
        "conditions_correct": conditions_ok,
        "section_correct": section_ok,
        "drawing_json_created": drawing_json,
        "dwg_saved": dwg_saved,         # None = この実行では作図していない
        "dwg_measured": dwg_measured,   # None = 寸法は確かめていない
    }
