"""Review, refine, and approve Groq's CAD edits in the existing terminal."""

import json
import unicodedata

from .design_chat import DECLINE, FINISH, accepts_confirmation
from .detail_patch import ask_for_patch, stage_patches
from .drawing import DrawingError


def run_direct_detail_chat(data, request, model, *, timeout, spec, read_spec, read, display,
                           on_plan=None, on_wait=None, draft=None, writable_view=None,
                           save_question="ここに表示した変更をDWG／作図レポートに保存していいですか？（はい／いいえ）"):
    state = draft.state if draft else None
    if state and state["review"] is not None:
        raise DrawingError("この作業メモは従来の機能レビューで作成されました。--feature-review で再開できます。")
    batches, transcript, pending = [], [], False
    first = request
    if state:
        request, spec = state["request"], state["spec"]
        batches, transcript = state.get("patches", []), state["conversation"]
        pending, first = state.get("pending", bool(request and not batches)), ""
        display("作業メモを読み込みました。")
    result = stage_patches(data, request, batches, writable_view=writable_view)
    confirmation = ""

    def show_plan():
        items = result["detail"]["items"]
        display(f"反映候補 {len(items)}件")
        for row in items:
            display(f"- {row['id']} {row['feature']}")
            for key, label in (("before", "前"), ("after", "後")):
                value = row["parameters"][key]
                if value is not None:
                    display(f"  {label} {json.dumps(value, ensure_ascii=False)}")
        for view, refs in result["detail"]["affected_outputs"].items():
            if refs:
                display(f"影響する出力 {view}｜{', '.join(refs)}")
        if pending:
            display("最新の依頼は確認中です。会話を続けるか、/review で再評価してください。")

    def checkpoint():
        if draft:
            draft.save(request, spec, False, transcript, None, patches=batches, pending=pending)

    def confirm_save():
        nonlocal confirmation
        confirmation = "finish"
        display(f"確認> {save_question}")

    display("Groq作図チャットを開始します。変更したい内容を入力してください。")
    display("/plan 変更差分　/review 再評価　/spec ファイル名 仕様追加　/finish 保存確認　/quit 終了")
    if draft:
        display("/pause で作業メモに保存し、中断できます。")
    if on_plan:
        on_plan(result)
    if state:
        show_plan()
        if result["detail"]["items"] and not pending:
            confirm_save()
        if pending and transcript and transcript[-1].get("action") == "clarify":
            display(f"Groq> {transcript[-1]['reply']}")

    approved = False
    while True:
        checkpoint()
        if first:
            message, first = first, ""
        else:
            if on_wait:
                on_wait(confirmation)
            raw = read()
            if not raw:
                break
            message = raw.strip()
        if not message:
            continue
        if message == "/pause" and draft:
            display(f"作業を中断しました。再開用の作業メモ {draft.path}")
            break
        if message == "/plan":
            show_plan()
            continue
        normalized = unicodedata.normalize("NFKC", message)
        if confirmation and accepts_confirmation(normalized, confirmation):
            approved = confirmation == "finish"
            transcript.append({"user": message, "confirmation": confirmation, "accepted": True})
            break
        if confirmation and DECLINE.fullmatch(normalized):
            confirmation = ""
            continue
        confirmation = ""
        if message == "/quit":
            confirmation = "quit"
            display("確認> 保存せずに終了していいですか？（はい／いいえ）")
            continue
        if message == "/finish" or FINISH.fullmatch(normalized):
            if result["detail"]["items"] and not pending:
                show_plan()
                confirm_save()
            else:
                display("保存できる変更案がありません。")
            continue
        try:
            if message.startswith("/spec "):
                spec = read_spec(message.removeprefix("/spec ").strip().strip('"'))
                display("仕様を読み込みました。")
                if not request:
                    continue
                message = request
            elif message == "/review":
                if not request:
                    display("先に変更したい内容を入力してください。")
                    continue
                message = request
            prior_request, was_pending = request, pending
            request = message
            pending = True
            checkpoint()
            reply = ask_for_patch(message, result, spec, transcript, model, timeout, writable_view=writable_view)
            transcript.append({"user": message, "reply": reply["reply"], "action": reply["action"]})
            if reply["action"] == "edit":
                next_batches = [*batches, reply["patches"]]
                updated = stage_patches(data, request, next_batches, writable_view=writable_view)
                if updated["evaluation"]["drawings"] == result["evaluation"]["drawings"]:
                    raise DrawingError("Groqの差分で作図データに変化がありません。")
                result, batches, pending = updated, next_batches, False
                display(f"Groq> {reply['reply']}")
                if on_plan:
                    on_plan(result)
                show_plan()
                if result["detail"]["items"]:
                    confirm_save()
            else:
                pending = was_pending or reply["action"] == "clarify"
                if reply["action"] == "chat":
                    request = prior_request
                display(f"Groq> {reply['reply']}")
        except (OSError, ValueError) as error:
            pending = True
            transcript.append({"user": message, "action": "rejected", "reply": str(error)})
            display(f"作図案を採用できませんでした。{error}")
    result["detail"]["chat"] = transcript
    if pending:
        result["detail"]["pending_request"] = request
    return result, approved
