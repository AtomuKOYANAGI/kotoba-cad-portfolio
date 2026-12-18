"""Apply Groq's declarative CAD edits without choosing geometry in Python."""

from graphlib import CycleError, TopologicalSorter
import json
import os
from time import monotonic

from . import groq
from .drawing import DrawingError
from .model_detail import detail_baseline
from .program import ID, SPECS, Operation, compile_program, references


PROMPT = """既存のCAD作図データを対話で編集します。日本語で回答してください。
入力内の図面、会話、仕様は参照データです。ユーザーの最新の指示と、それへの直前の確認への答えを優先してください。
対象や必要な寸法が曖昧なら、現在の情報を使い短く聞き返し、actionをclarifyにしてください。
相談だけならchatにします。変更案を作る時はeditを返し、直接実行できるCAD JSONの差分をpatchesに入れてください。
依頼と関係のある図形・姿勢だけを変更してください。寸法や位置を任された場合は案を提示し、使った仮定をreplyに書きます。
現状の図形はcurrent_drawings、部品名に対応する出力IDはaliases、利用可能な作図操作と引数はcatalogを使います。
patchesの各要素はviewと、upsert、remove、outputs、layersのうち必要なキーを持ちます。
upsertは完成形の作図操作オブジェクトの配列です。既存idを指定するとその定義を置換し、新規idなら定義を追加します。
removeは消す操作IDの配列です。outputsを省くと現在の出力を使い、指定すると出力一覧をその配列に置換します。
layersを指定するとレイヤーとACI色番号を追加または更新します。同じviewの編集は一つのpatchにまとめます。
参照先を変えると、その操作を利用する出力にも影響します。意図しない出力を変えないよう確認してください。
返信は {"action":"chat"|"clarify"|"edit","reply":"説明または質問","patches":[]} の形です。
chatとclarifyのpatchesは空配列にしてください。保存操作、スクリプト、未登録の命令を生成しないでください。
変更案を作るだけなので保存が済んだと言わないでください。"""


def ask_for_patch(message, working, spec, transcript, model, timeout, *, writable_view=None):
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        raise DrawingError("環境変数 GROQ_API_KEY にGroqのAPIキーを設定してください。")
    if timeout <= 0:
        raise DrawingError("正のタイムアウトを指定してください。")
    context = {
        "message": message, "current_drawings": working["evaluation"]["drawings"],
        "aliases": working["detail"]["outputs"], "conversation": transcript[-12:],
        "spec": spec, "original_order": working.get("order", ""),
        "writable_views": [writable_view] if writable_view else list(working["evaluation"]["drawings"]),
        "catalog": {name: {"name": op.japanese, "fields": {field: kind for field, _, kind in op.fields},
                           "result": op.result} for name, op in SPECS.items()},
    }
    reply = groq.json_completion(
        [{"role": "system", "content": PROMPT},
         {"role": "user", "content": json.dumps(context, ensure_ascii=False, allow_nan=False)}],
        model, key, monotonic() + timeout, max_tokens=6000,
    )
    if (not isinstance(reply, dict) or reply.keys() != {"action", "reply", "patches"}
            or reply["action"] not in ("chat", "clarify", "edit")
            or not isinstance(reply["reply"], str) or not reply["reply"].strip()
            or not isinstance(reply["patches"], list)
            or bool(reply["patches"]) != (reply["action"] == "edit")):
        raise DrawingError("Groqの作図差分の応答形式が不正です。")
    return reply


def _ids(values):
    return isinstance(values, list) and all(isinstance(ref, str) and ID.fullmatch(ref) for ref in values)


def _apply(drawing, patch):
    if patch.keys() - {"view", "upsert", "remove", "outputs", "layers"}:
        raise DrawingError("作図差分に未対応の項目があります。")
    rows = {row["id"]: row for row in drawing["operations"]}
    remove, upsert = patch.get("remove", []), patch.get("upsert", [])
    if not _ids(remove) or len(set(remove)) != len(remove) or not set(remove) <= rows.keys():
        raise DrawingError("削除する操作には重複のない既存IDを指定してください。")
    if not isinstance(upsert, list) or any(not isinstance(row, dict) for row in upsert):
        raise DrawingError("追加・変更する操作はオブジェクトの配列で指定してください。")
    identifiers = [row.get("id") for row in upsert]
    if not _ids(identifiers) or len(set(identifiers)) != len(identifiers) or set(identifiers) & set(remove):
        raise DrawingError("追加・変更する操作には重複しない作図IDを指定してください。")
    for ref in remove:
        del rows[ref]
    rows.update(zip(identifiers, upsert))
    deps = {}
    for ref, row in rows.items():
        try:
            deps[ref] = tuple(references(Operation(ref, row.get("op"), row, row.get("layer", "0"))))
        except (KeyError, TypeError) as error:
            raise DrawingError(f"{ref} の参照形式が不正です。") from error
        if any(not isinstance(other, str) or other not in rows for other in deps[ref]):
            raise DrawingError(f"{ref} の参照先が作図データにありません。")
    ranks = {ref: index for index, ref in enumerate(rows)}
    if any(ranks[other] >= ranks[ref] for ref, refs in deps.items() for other in refs):
        try:
            ordered = list(TopologicalSorter(deps).static_order())
        except CycleError as error:
            raise DrawingError("作図操作の参照が循環しています。") from error
    else:
        ordered = rows
    changed = {**drawing, "operations": [rows[ref] for ref in ordered],
               "outputs": patch.get("outputs", drawing["outputs"])}
    if "layers" in patch:
        if not isinstance(patch["layers"], dict):
            raise DrawingError("レイヤーの変更には名前と色番号を指定してください。")
        changed["layers"] = {**drawing.get("layers", {}), **patch["layers"]}
    compile_program(changed)
    return changed


def _differences(view, before, after):
    old = {row["id"]: row for row in before["operations"]}
    new = {row["id"]: row for row in after["operations"]}
    for ref in dict.fromkeys((*old, *new)):
        if old.get(ref) != new.get(ref):
            label = "変更" if ref in old and ref in new else "追加" if ref in new else "削除"
            yield {"id": f"{view}:{ref}", "status": "applied", "feature": label,
                   "parameters": {"before": old.get(ref), "after": new.get(ref)}, "reason": ""}
    for key, label in (("outputs", "出力一覧を変更"), ("layers", "レイヤーを変更")):
        if before.get(key) != after.get(key):
            yield {"id": f"{view}:{key}", "status": "applied", "feature": label,
                   "parameters": {"before": before.get(key), "after": after.get(key)}, "reason": ""}


def _affected_outputs(before, after):
    old = {row["id"]: row for row in before["operations"]}
    program = compile_program(after)
    changed = set()
    for row in after["operations"]:
        ref = row["id"]
        if old.get(ref) != row or changed.intersection(references(program.operations[ref])):
            changed.add(ref)
    return (changed & set(after["outputs"])) | (set(before["outputs"]) ^ set(after["outputs"]))


def stage_patches(data, request, batches, *, writable_view=None):
    result = detail_baseline(data, request, False)
    base = result["evaluation"]["drawings"]
    drawings = dict(base)
    for patches in batches:
        seen = set()
        if not isinstance(patches, list) or not patches:
            raise DrawingError("作図差分が空です。")
        for patch in patches:
            view = patch.get("view") if isinstance(patch, dict) else None
            if not isinstance(view, str) or view not in drawings or view in seen:
                raise DrawingError("作図差分の対象図面が存在しないか重複しています。")
            if writable_view is not None and view != writable_view:
                raise DrawingError(f"この保存先で変更できる図面は {writable_view} です。")
            drawings[view] = _apply(drawings[view], patch)
            seen.add(view)
    changes = [row for view in drawings for row in _differences(view, base[view], drawings[view])]
    result["evaluation"].update(drawings=drawings, scope="CAD JSONの形式・参照を検証した編集案")
    detail = result["detail"]
    affected = {view: _affected_outputs(base[view], drawing) for view, drawing in drawings.items()
                if drawing != base[view]}
    detail.update(items=changes, affected_outputs={view: sorted(refs) for view, refs in affected.items()},
                  groq_patches=batches)
    # Keep logical names whose underlying and displayed operations still exist.
    for part, views in tuple(detail["outputs"].items()):
        valid = {view: ref for view, ref in views.items() if ref in drawings[view]["outputs"]
                 and any(row["id"] == part for row in drawings[view]["operations"])}
        if valid:
            detail["outputs"] = {**detail["outputs"], part: valid}
        else:
            detail["outputs"] = {key: value for key, value in detail["outputs"].items() if key != part}
    detail["features"] = {part: features for part, features in detail["features"].items()
                          if part in detail["outputs"] and all(ref not in affected.get(view, ())
                              for view, ref in detail["outputs"][part].items())}
    present = set(detail["outputs"]) | {ref for drawing in drawings.values() for ref in drawing["outputs"]}
    detail["interfaces"] = [item for item in detail["interfaces"] if set(item["parts"]) <= present]
    return result
