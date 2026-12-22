from argparse import ArgumentParser, Namespace
from decimal import Decimal
import json
from pathlib import Path
import sys

from .autocad import export_dwg, reopen_dwg
from .beam_design import design_beam, engineering_catalog
from .beam_order import DEFAULT_TIMEOUT, draft_beam_order
from .beam_sections import compare_beam_sections
from .com_catalog import LIBRARIES, search_methods
from .com_executor import run_in_autocad
from .com_program import compile_com_program, compile_com_script
from .design_chat import accepts_confirmation, run_design_chat
from .design_review import run_design_review
from .detail_chat import run_detail_chat
from .detail_draft import DetailDraft
from .detail_source import load_detail_source, record_dwg_files
from .detail_update import prepare_update, save_detail_update
from .direct_detail_chat import run_direct_detail_chat
from .drawing import DrawingError, _unique_keys, compile_order, decode_drawing
from .drone_layout import prepare_layout, supports_layout
from .groq import DEFAULT_MODEL as DEFAULT_GROQ_MODEL, DEFAULT_TIMEOUT as GROQ_TIMEOUT
from .groq_beam import plan_groq_beam
from .redaction import redact_order
from .language import Lexicon
from .model_detail import DEFAULT_REQUEST
from .program import catalog, compile_program, compile_script
from .robot import ArmSpec, build_arm
from .robot_design import design_robot
from .robot_order import interpret_robot_order
from .robot_task import RobotCatalog, RobotTask
from .stock_beam import StockDesign, design_stock_beam


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _write_json(value: dict, path: Path | None = None) -> None:
    serialized = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(serialized)
    else:
        sys.stdout.write(serialized)


def _load_stock(path: Path | None) -> StockDesign | None:
    if path is None:
        return None
    values = json.loads(_read(path), object_pairs_hook=_unique_keys, parse_float=Decimal)
    return StockDesign.load(values)


def _select_beam(conditions: dict, compare_sections: bool, stock: StockDesign | None):
    if stock is not None:
        return design_stock_beam(conditions, stock)
    solve = compare_beam_sections if compare_sections else design_beam
    return solve(conditions)


def _confirm_groq_send(sent: str, removed: list[str], lost: list[str], *, skip: bool, redacted: bool) -> str:
    """Groqへ送る文を表示し、利用者が y と答えたときだけ先へ進む。確認の方法を返す。"""
    lines = ["", "=== Groqへ送る文 ===", sent, "=== 送る文はここまで ===", ""]
    if redacted:
        lines += ["=== Pythonが除いたもの ===", *(f"- {item}" for item in removed or ["なし"]), ""]
    else:
        lines += ["（--no-redact: 顧客情報を除かずに注文全文を送ります）", ""]
    if lost:
        lines += ["=== 注意: 設計条件が伏せ字で消えました ===", *(f"- {item}" for item in lost),
                  "顧客情報と同じ語の中にあり、分けられませんでした。注文文を書き直すか、消えてよい語か確認してください。", ""]
    lines += [
        "敬称のない人名や、「株式会社」などの付かない顧客名は、規則では見つけられません。残っていないか確認してください。",
        "このほかに、指示文、カタログの検索結果、上の文からPythonが読み取った数値を送ります。",
    ]
    print("\n".join(lines), file=sys.stderr, flush=True)
    if skip and lost:
        raise DrawingError("設計条件が伏せ字で消えたため、--yes では送信しません。--yes を外して送る文を確認してください。")
    if skip:
        print("--yes が指定されたため、確認を省略して送ります。", file=sys.stderr, flush=True)
        return "skipped_by_yes_option"
    print("この内容をGroqへ送りますか？ [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
        raise DrawingError("送信を取り消しました。Groqには何も送っていません。注文文を直してから再実行してください。")
    return "accepted"


def _run_groq_beam(options) -> int:
    paths = [path for path in (options.out, options.report, options.dwg) if path is not None]
    destinations = [path.resolve() for path in paths]
    if len(destinations) != len(set(destinations)) or any(
        path.exists() or path.is_symlink() or not path.parent.is_dir() for path in paths
    ):
        raise DrawingError("出力先には既存フォルダ内の異なる新しいファイル名を指定してください。")
    if options.dwg is not None and options.dwg.suffix.lower() != ".dwg":
        raise DrawingError("--dwg には.dwgファイル名を指定してください。")

    stock = _load_stock(options.stock)
    order = _read(options.file)
    sent, removed, lost = (order.strip(), [], []) if options.no_redact else redact_order(order)
    if not sent.strip():
        raise DrawingError("設計条件を含む文が見つからず、Groqへ送る文がありません。")
    confirmation = _confirm_groq_send(sent, removed, lost, skip=options.yes, redacted=not options.no_redact)
    plan = plan_groq_beam(
        sent, options.model, timeout=options.timeout,
        compare_sections=options.compare_sections, stock_design=stock is not None, original_order=order,
    )
    plan["redaction"] = {
        "applied": not options.no_redact, "removed_count": len(removed), "lost_conditions": lost,
        "human_confirmation": confirmation,
    }
    drawing = None
    if plan["status"] == "ready":
        report, drawing = _select_beam(plan["conditions"], options.compare_sections, stock)
        plan["status"] = report["status"]
        plan["design"] = report
    if options.report is not None:
        _write_json(plan, options.report)
        result = {
            "status": plan["status"], "questions": plan["questions"], "report": str(options.report),
        }
        if (options.compare_sections or stock is not None) and "design" in plan:
            result["selected"] = plan["design"]["selected"]
        if options.compare_sections and "design" in plan:
            result["mass_reduction_vs_solid_pct"] = plan["design"]["mass_reduction_vs_solid_pct"]
    else:
        result = plan

    if drawing is not None:
        if options.out is not None:
            _write_json(drawing, options.out)
            result["drawing"] = str(options.out)
        if options.dwg is not None:
            result["dwg"] = str(export_dwg(
                drawing, options.dwg, options.progid, options.template, attach=options.attach,
            ))
    _write_json(result)
    if plan["status"] == "review_required":
        return 4
    return 0 if drawing is not None else 3


def _check_robot_outputs(options) -> None:
    artifacts = [path for path in (options.report, options.pick_drawing, options.place_drawing) if path is not None]
    if len({path.resolve() for path in artifacts}) != len(artifacts) or any(
        path.exists() or path.is_symlink() or not path.parent.is_dir() for path in artifacts
    ):
        raise DrawingError("出力先には既存フォルダ内の異なる新しいファイル名を指定してください。")


def _run_robot_design(options, task_values: dict, order_interpretation=None) -> int:
    _check_robot_outputs(options)
    task = RobotTask.load(task_values)
    catalog = RobotCatalog.load(json.loads(_read(options.parts), object_pairs_hook=_unique_keys))
    result = design_robot(task, catalog)
    if order_interpretation is not None:
        result.report["order_interpretation"] = order_interpretation
    _write_json(result.report, options.report)
    for drawing, output in ((result.pick, options.pick_drawing), (result.place, options.place_drawing)):
        if drawing is not None and output is not None:
            _write_json(drawing, output)
    return 0 if result.pick is not None else 3


def _run_robot_order(options) -> int:
    _check_robot_outputs(options)
    context = json.loads(_read(options.installation), object_pairs_hook=_unique_keys)
    interpreted = interpret_robot_order(_read(options.file), context, options.model, options.timeout)
    if interpreted["status"] != "ready":
        _write_json(interpreted, options.report)
        return 4
    task = interpreted.pop("task")
    return _run_robot_design(options, task, interpreted)


def _robot_design_options(command: ArgumentParser) -> None:
    command.add_argument("--parts", type=Path, required=True, help="台座・リンク・関節セットの部品カタログ")
    command.add_argument("--pick-drawing", type=Path, help="把持姿勢の作図JSON")
    command.add_argument("--place-drawing", type=Path, help="配置姿勢の作図JSON")
    command.add_argument("--report", type=Path, help="選定理由・経路・荷重・部品表のJSON")


def _beam_selection_options(parser: ArgumentParser) -> None:
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--compare-sections", action="store_true", help="中実矩形と矩形中空を比較して断面を選択")
    selection.add_argument("--stock", type=Path, help="在庫断面と取り付け条件のJSONを使って断面を選択")


def _export_review_drawings(drawings: dict, output: Path, report_path: Path, options, *, keep_open=False) -> dict:
    if not drawings:
        return {"status": "drawing_unavailable", "files": {}}
    destinations = {"initial": output} if "initial" in drawings else {
        name: output.with_name(f"{output.stem}-{name}{output.suffix}") for name in drawings
    }
    files = {}
    display = {"keep_open": True} if keep_open else {}
    try:
        if any(path.resolve() == report_path.resolve() or path.exists() or path.is_symlink()
               for path in destinations.values()):
            raise DrawingError("DWGの出力先にはレポートと異なる新しいファイル名を指定してください。")
        for name, path in destinations.items():
            files[name] = str(export_dwg(
                drawings[name], path, options.progid, options.template, attach=options.attach, **display,
            ))
    except (DrawingError, OSError) as error:
        return {"status": "export_failed", "files": files, "error": str(error)}
    return {"status": "saved", "files": files}


def _resume_review_export(options) -> int:
    report = json.loads(_read(options.drawing), object_pairs_hook=_unique_keys)
    chat = report.get("chat") if isinstance(report, dict) else None
    if isinstance(chat, dict) and chat.get("pending_review"):
        raise DrawingError("設計チャットの追記が未評価です。最新の設計条件を評価してからDWGを出力してください。")
    evaluation = report.get("evaluation") if isinstance(report, dict) else None
    drawings = evaluation.get("drawings") if isinstance(evaluation, dict) else None
    output = options.out
    if output.suffix.lower() != ".dwg" or not output.parent.is_dir():
        raise DrawingError("--out には既存フォルダ内の.dwgファイル名を指定してください。")
    layout = None
    original_order = (chat.get("original_order") if isinstance(chat, dict) else None)
    if isinstance(report, dict) and not drawings and supports_layout(report, original_order or report.get("order")):
        if output.resolve() == options.drawing.resolve() or output.exists() or output.is_symlink():
            raise DrawingError("DWGの出力先にはレポートと異なる新しいファイル名を指定してください。")
        prepared = prepare_layout(report, lambda: _terminal_input("寸法> "),
                                  lambda message: print(message, file=sys.stderr, flush=True))
        if prepared is None or not accepts_confirmation(_ask_in_terminal("この方針でDWGを保存していいですか？（はい／いいえ）")):
            _write_json({"status": "skipped", "reason": "drone_layout_not_confirmed", "files": {}})
            return 3
        layout = prepared["drone_layout"]
        drawings = prepared["evaluation"]["drawings"]
    if not isinstance(drawings, dict) or set(drawings) not in ({"initial"}, {"pick", "place"}):
        raise DrawingError("レビューJSONに出力できる作図データがありません。")
    for drawing in drawings.values():
        if not isinstance(drawing, dict) or drawing.get("schema_version") != 2:
            raise DrawingError("レビューJSONの作図データはschema_version 2を指定してください。")
        compile_program(drawing)
    result = _export_review_drawings(drawings, output, options.drawing, options)
    if layout is not None:
        result["drone_layout"] = layout
    _write_json(result)
    return 0 if result["status"] == "saved" else 2


def _terminal_input(prompt):
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return sys.stdin.readline()
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return None


def _ask_in_terminal(question):
    return _terminal_input(f"\n{question}\n回答（空欄で終了）> ")


def _run_model_detail(options, *, browser=None):
    display = browser.display if browser else lambda message: print(message, file=sys.stderr, flush=True)
    source = options.source
    dwg = options.dwg
    if options.rebuild_from_report and (not options.in_place or options.source_report is None):
        raise DrawingError("--rebuild-from-report には --in-place と --source-report を指定してください。")
    if options.in_place and (source.suffix.casefold() != ".dwg" or options.report is not None):
        raise DrawingError("--in-place には更新するDWGを指定してください。レポートは保存時の対応ファイルを使用します。")
    report_path = options.report or (dwg.with_name(f"{dwg.stem}-review.json") if dwg else None)
    paths = [path for path in (report_path, dwg) if path is not None]
    resolved = [path.resolve() for path in paths]
    if (len(resolved) != len(set(resolved)) or source.resolve() in resolved
            or any(path.exists() or path.is_symlink() or not path.parent.is_dir() for path in paths)):
        raise DrawingError("詳細版の出力先には初版と異なる新しいファイル名を指定してください。")
    if dwg is not None and dwg.suffix.lower() != ".dwg":
        raise DrawingError("--dwg には.dwgファイル名を指定してください。")
    data, source_report = load_detail_source(
        source, options.source_report, rebuild_from_report=options.rebuild_from_report
    )
    if source_report != source:
        display(f"保存時の設計データから再開します。{source_report}")
    update = (prepare_update(source, source_report, data, rebuild_from_report=options.rebuild_from_report)
              if options.in_place else None)
    if update is not None:
        report_path = update.report
        display(f"承認後に同じDWGを更新します。復元用に更新前の版を保存します。{update.source}")

    def read_spec(path):
        return json.loads(_read(Path(path)), object_pairs_hook=_unique_keys)

    spec = read_spec(options.spec) if options.spec else None
    draft = None
    request = options.request if options.request is not None else (DEFAULT_REQUEST if browser and options.feature_review else "")
    if options.draft is not None:
        if browser:
            raise DrawingError("--draft は端末の詳細化チャットで使います。")
        draft = DetailDraft(options.draft, source, data,
                            protected_paths=(source, source_report, report_path, dwg, options.spec, options.template),
                            dwg_hash=update.source_hash if update else None)
        if draft.state is not None and (options.request is not None or options.spec is not None):
            raise DrawingError("作業メモを再開するときは --request と --spec を省き、チャットで変更してください。")
        display(f"作業メモ {draft.path}")
    confirmation = {}
    if options.rebuild_from_report:
        display("指定レポートの図形をもとに詳細化します。現在のDWGの編集内容は復元用コピーに残します。")
        confirmation["save_question"] = (
            "現在のDWGをバックアップし、指定レポートから作った詳細版で同じDWGを更新していいですか？"
            "（はい／いいえ、または変更指示）"
        )
    if browser:
        browser.load_source(data, source.name, rebuilding=options.rebuild_from_report,
                            saves_dwg=update is not None or dwg is not None)
    if options.feature_review and draft and draft.state and "patches" in draft.state:
        raise DrawingError("この作業メモはGroq作図チャットで作成されました。--feature-review を省いて再開してください。")
    run_chat = run_detail_chat if options.feature_review else run_direct_detail_chat
    chat_options = {"concise": browser is None} if options.feature_review else {"writable_view": update.view if update else None}
    result, approved = run_chat(
        data, request, options.model, timeout=options.timeout, spec=spec, read_spec=read_spec,
        read=browser.read if browser else lambda: _terminal_input("\nあなた> "),
        display=display, on_plan=browser.show_plan if browser else None,
        on_wait=browser.wait_for_input if browser else None, draft=draft, **chat_options, **confirmation,
    )
    detail = result["detail"]
    detail["source"] = str(source)
    if source_report != source:
        detail["source_report"] = str(source_report)
    if options.rebuild_from_report:
        detail["rebuilt_from_report"] = True
    applied = [item for item in detail["items"] if item["status"] == "applied"]
    counts = {}
    for item in detail["items"]:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    if not approved:
        result["status"] = "detail_paused" if draft else ("detail_not_confirmed" if applied else "detail_unchanged")
        result["evaluation"] = {"status": "not_applied"}
        detail["items"] = [{**item, "status": "proposed"} if item["status"] == "applied" else item
                           for item in detail["items"]]
        if applied:
            counts["proposed"] = counts.pop("applied")
        detail.pop("outputs")
        detail.pop("features")
        result["dwg_export"] = {"status": "skipped", "reason": result["status"], "files": {}}
    elif update is not None:
        def export_staged(drawing, staged):
            return export_dwg(drawing, staged, options.progid, options.template, attach=options.attach,
                              closed_source=update.source)

        save_detail_update(update, result, export=export_staged)
        if options.attach:
            try:
                reopen_dwg(update.source, options.progid)
            except DrawingError as error:
                result["display_error"] = str(error)
    elif dwg is not None:
        with report_path.open("x", encoding="utf-8") as stream:
            result["dwg_export"] = _export_review_drawings(
                result["evaluation"]["drawings"], dwg, report_path, options, keep_open=options.attach
            )
            record_dwg_files(result)
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    if update is None and ((approved and dwg is None) or (not approved and draft is None)):
        _write_json(result, report_path)
    if draft and approved and result.get("dwg_export", {}).get("status") != "export_failed":
        try:
            draft.complete()
        except (OSError, DrawingError) as error:
            display(f"変更は確定しました。作業メモの完了状態を更新できませんでした。{error}")
    summary = {"status": result["status"], "revision": detail["revision"],
               "report": str(report_path) if report_path is not None and (approved or draft is None) else None,
               "items": counts}
    if draft:
        summary["draft"] = str(draft.path)
    for name in ("dwg_export", "backup", "display_error"):
        if name in result:
            summary[name] = result[name]
    if report_path is not None or draft:
        _write_json(summary)
    if browser:
        continuation = None
        if update is not None:
            continuation = options
            if approved:
                continuation = Namespace(**{
                    **vars(options), "source": update.source, "source_report": update.report,
                    "rebuild_from_report": False,
                })
            summary["close_dwg_before_next_save"] = approved and options.attach and "display_error" not in result
        browser.finish(summary, continuation=continuation)
    if dwg is not None and result["dwg_export"]["status"] == "export_failed":
        return 2
    return 0 if approved or draft or (dwg is None and update is None) else 3


def _run_design_review(options) -> int:
    dwg = options.dwg
    output = options.report
    if dwg is None and options.interactive and not options.no_dwg and sys.platform == "win32":
        dwg = (output or options.file).with_suffix(".dwg")
    if dwg is not None:
        if dwg.suffix.lower() != ".dwg" or not dwg.parent.is_dir():
            raise DrawingError("--dwg には既存フォルダ内の.dwgファイル名を指定してください。")
        if dwg.exists() or dwg.is_symlink():
            raise DrawingError("--dwg には新しいファイル名を指定してください。")
        if output is None:
            output = dwg.with_name(f"{dwg.stem}-review.json")
        if output.resolve() == dwg.resolve():
            raise DrawingError("レポートとDWGには異なる出力先を指定してください。")
    if output is not None and (output.exists() or output.is_symlink() or not output.parent.is_dir()):
        raise DrawingError("レポートには既存フォルダ内の新しいファイル名を指定してください。")
    context = {name: json.loads(_read(path), object_pairs_hook=_unique_keys)
               for name, path in (("beam_spec", options.beam_spec), ("installation", options.installation),
                                  ("parts", options.parts)) if path is not None}
    if options.interactive:
        context["ask"] = _ask_in_terminal

    def review_order(order):
        return run_design_review(order, options.model, timeout=options.timeout, **context)

    order = _read(options.file)
    if options.chat:
        report = run_design_chat(order, options.model, timeout=options.timeout, review=review_order,
                                 read=lambda: _terminal_input("\nあなた> "),
                                 display=lambda message: print(message, file=sys.stderr, flush=True),
                                 request_drawing=dwg is not None)
    else:
        report = review_order(order)
    evaluation = report["evaluation"]
    chat = report.get("chat", {})
    pending_review = chat.get("pending_review", False)
    if dwg is not None:
        with output.open("x", encoding="utf-8") as stream:
            if pending_review:
                report["dwg_export"] = {"status": "skipped", "reason": "chat_changes_pending", "files": {}}
            elif options.chat and chat["end_reason"] != "finalized":
                report["dwg_export"] = {"status": "skipped", "reason": "chat_design_not_confirmed", "files": {}}
            elif evaluation["status"] != "pass" or report["status"] != "review_ready":
                reason = "evaluation_not_passed" if evaluation["status"] != "pass" else "review_incomplete"
                report["dwg_export"] = {"status": "skipped", "reason": reason, "files": {}}
            else:
                report["dwg_export"] = _export_review_drawings(evaluation.get("drawings", {}), dwg, output, options)
            record_dwg_files(report)
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    else:
        _write_json(report, output)
    if output is not None:
        summary = {"status": report["status"], "evaluation": evaluation["status"], "report": str(output)}
        if options.chat:
            summary["pending_review"] = pending_review
            summary["end_reason"] = chat["end_reason"]
        if evaluation["status"] == "input_required":
            summary["findings"] = evaluation["findings"]
        if dwg is not None:
            summary["dwg_export"] = report["dwg_export"]
        _write_json(summary)
    status_code = {"review_failed": 2, "input_required": 4, "concept_only": 4, "outside_model": 4}.get(report["status"], 0)
    if (options.chat and dwg is None and report["status"] == "concept_only" and not pending_review
            and chat["end_reason"] in {"finalized", "quit"}):
        return 0
    if dwg is not None:
        export_status = report["dwg_export"]["status"]
        if export_status == "export_failed":
            return 2
        if export_status in {"drawing_unavailable", "skipped"} and status_code == 0:
            return 3
    return status_code


def main() -> int:
    parser = ArgumentParser(description="日本語の注文と作図命令からJSONとDWGを生成します。")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("analyze", "登録語彙と数量を抽出"), ("compile", "日本語の注文を作図JSONに変換")):
        command = commands.add_parser(name, help=help_text)
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--text", help="日本語の注文文")
        source.add_argument("--file", type=Path, help="UTF-8の注文文ファイル")
        if name == "compile":
            command.add_argument("--out", type=Path, help="作図JSONの保存先")

    script = commands.add_parser("compile-script", help="日本語の登録命令列をJSON v2に変換")
    script.add_argument("file", type=Path)
    script.add_argument("--out", type=Path)
    robot = commands.add_parser("robot", help="寸法と関節角度からロボットアームの作図JSONを生成")
    robot.add_argument("parameters", type=Path)
    robot.add_argument("--out", type=Path)
    robot.add_argument("--report", type=Path, help="関節と工具先端の座標JSONを保存")
    robot_design = commands.add_parser("robot-design", help="搬送条件から3軸アームを選び、経路と干渉を検証")
    robot_design.add_argument("task", type=Path, help="搬送条件のJSON")
    _robot_design_options(robot_design)
    groq_robot = commands.add_parser("groq-robot", help="日本語注文から3軸アームの搬送設計を実行")
    groq_robot.add_argument("file", type=Path, help="把持位置、配置位置、荷物質量、荷物寸法の日本語注文")
    groq_robot.add_argument("--installation", type=Path, required=True, help="確定済みの設置・関節制約JSON")
    groq_robot.add_argument("--model", default=DEFAULT_GROQ_MODEL)
    groq_robot.add_argument("--timeout", type=int, default=GROQ_TIMEOUT)
    _robot_design_options(groq_robot)

    review = commands.add_parser("groq-design-review", help="設計案を一つ作り、Pythonで評価してGroqでレビュー")
    review.add_argument("file", type=Path, help="UTF-8の注文文ファイル")
    review.add_argument("--beam-spec", type=Path, help="確定済みの片持ち梁設計条件JSON")
    review.add_argument("--installation", type=Path, help="確定済みのアーム設置・搬送条件JSON")
    review.add_argument("--parts", type=Path, help="確定済みのアーム部品カタログJSON")
    review.add_argument("--model", default=DEFAULT_GROQ_MODEL, help="GroqのモデルID")
    review.add_argument("--timeout", type=int, default=GROQ_TIMEOUT, help="Groqとの1回の対話を待つ上限（秒）")
    review_mode = review.add_mutually_exclusive_group()
    review_mode.add_argument("--interactive", action="store_true", help="不足条件を同じ端末で聞き返す")
    review_mode.add_argument("--chat", action="store_true", help="設計条件の追記や雑談を端末で受け付ける")
    review.add_argument("--report", type=Path, help="初期案、評価、レビュー、探索条件のJSON")
    review_dwg = review.add_mutually_exclusive_group()
    review_dwg.add_argument("--dwg", type=Path, help="合格案を保存するDWGのファイル名")
    review_dwg.add_argument("--no-dwg", action="store_true", help="Windowsで対話モードを使う場合もレビューのみ出力")
    review.add_argument("--progid", help="AutoCADのProgIDを指定（省略時は自動検出）")
    review.add_argument("--template", type=Path, help="AutoCAD DWTテンプレート（任意）")
    review.add_argument("--attach", action="store_true", help="起動中のAutoCADを使って新規図面を作成")

    detail = commands.add_parser("groq-detail", help="既存モデルの全部品と接続を見直し、詳細版を作成")
    detail.add_argument("source", type=Path, help="保存したDWG、作図JSON v2、または合格済みレポート")
    detail.add_argument("--source-report", type=Path, help="DWGに対応する保存時の作図データまたはレポート")
    detail.add_argument("--rebuild-from-report", action="store_true",
                        help="指定レポートから再作図して入力DWGを更新。--in-place と --source-report が必要")
    detail.add_argument("--request", help="詳細化チャットの初回の指示（端末では省略すると入力待ち）")
    detail.add_argument("--feature-review", action="store_true", help="従来の機能レビューとその作業メモを使用")
    detail.add_argument("--draft", type=Path, help="端末チャットの作業メモJSON。同じパスを指定すると再開")
    detail.add_argument("--spec", type=Path, help="確定した接続・穴配置の仕様JSON")
    detail.add_argument("--report", type=Path, help="詳細化の結果を保存する新しいJSON")
    detail_output = detail.add_mutually_exclusive_group()
    detail_output.add_argument("--dwg", type=Path, help="詳細版を保存する新しいDWG")
    detail_output.add_argument("--in-place", action="store_true", help="復元用のコピーを残し、入力DWGを更新")
    detail.add_argument("--model", default=DEFAULT_GROQ_MODEL, help="GroqのモデルID")
    detail.add_argument("--timeout", type=int, default=GROQ_TIMEOUT, help="Groqの応答を待つ上限（秒）")
    detail.add_argument("--progid", help="AutoCADのProgIDを指定（省略時は自動検出）")
    detail.add_argument("--template", type=Path, help="AutoCAD DWTテンプレート（任意）")
    detail.add_argument("--attach", action="store_true", help="起動中のAutoCADで作図し、詳細版を表示")
    detail.add_argument("--web", action="store_true", help="ローカルブラウザーで対話し、変更前後の立体を確認")

    mechanical = commands.add_parser("engineering-catalog", help="機械設計の計算式、適用条件、出典を表示")
    mechanical.add_argument("--out", type=Path)
    beam = commands.add_parser("beam-design", help="矩形片持ち梁の断面を選び、計算結果と作図JSONを生成")
    beam.add_argument("parameters", type=Path)
    beam.add_argument("--out", type=Path, help="作図JSONの保存先")
    beam.add_argument("--report", type=Path, help="計算と判定の結果JSONの保存先")
    _beam_selection_options(beam)
    beam_order = commands.add_parser("beam-order", help="Ollamaで片持ち梁の日本語注文を設計条件の下書きにする")
    beam_order.add_argument("file", type=Path)
    beam_order.add_argument("--model", required=True, help="ローカルにインストールしたOllamaモデル名")
    beam_order.add_argument("--out", type=Path)
    beam_order.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="Ollamaから次の応答を待つ上限（秒）")
    groq_beam = commands.add_parser("groq-beam", help="Groqで日本語の梁注文を解釈し、設計とDWG出力を実行")
    groq_beam.add_argument("file", type=Path, help="UTF-8の注文文ファイル")
    groq_beam.add_argument("--model", default=DEFAULT_GROQ_MODEL, help="GroqのモデルID")
    groq_beam.add_argument("--timeout", type=int, default=GROQ_TIMEOUT, help="Groqとの対話を待つ上限（秒）")
    groq_beam.add_argument("--out", type=Path, help="作図JSONの保存先")
    groq_beam.add_argument("--report", type=Path, help="計画、参照カタログ、計算結果の保存先")
    _beam_selection_options(groq_beam)
    groq_beam.add_argument("--dwg", type=Path, help="WindowsとAutoCADでDWGを保存")
    groq_beam.add_argument("--progid", help="AutoCADのProgIDを指定（省略時は自動検出）")
    groq_beam.add_argument("--template", type=Path, help="AutoCAD DWTテンプレート（任意）")
    groq_beam.add_argument("--attach", action="store_true", help="起動中のAutoCADを使って新規図面を作成")
    groq_beam.add_argument("--yes", action="store_true", help="送信前の確認を省略（伏せ字は行う）")
    groq_beam.add_argument("--no-redact", action="store_true", help="顧客情報を除かずに注文全文を送る（過去の実験の再現用）")
    verify = commands.add_parser("validate", help="作図JSONを事前検証して要約を表示")
    verify.add_argument("drawing", type=Path)
    index = commands.add_parser("catalog", help="対応する日本語、引数、AutoCADメソッドを一覧化")
    index.add_argument("--out", type=Path)

    api = commands.add_parser("api-catalog", help="AutoCAD Mechanical 2026のActiveXメソッドを検索")
    api.add_argument("--library", choices=LIBRARIES)
    api.add_argument("--query", default="", help="メソッド名または対象オブジェクト名の一部")
    api.add_argument("--out", type=Path)
    com_script = commands.add_parser("compile-activex", help="日本語のActiveX命令列をJSON v3に変換")
    com_script.add_argument("file", type=Path)
    com_script.add_argument("--out", type=Path)
    run = commands.add_parser("run-activex", help="ActiveX JSONを実行して戻り値を表示")
    run.add_argument("drawing", type=Path)
    run.add_argument("--progid", default="AutoCAD.Application.25.1")
    run.add_argument("--active-drawing", action="store_true", help="起動中のAutoCADのアクティブ図面を操作")
    run.add_argument("--report", type=Path, help="実行結果JSONを保存")

    dwg = commands.add_parser("export", help="作図JSONからAutoCADでDWGを保存")
    dwg.add_argument("drawing", type=Path)
    dwg.add_argument("--out", type=Path, required=True)
    dwg.add_argument("--from-review", action="store_true", help="保存済みのレビューJSONから作図データを読み込む")
    dwg.add_argument("--progid", help="AutoCADのProgIDを指定（省略時は自動検出）")
    dwg.add_argument("--template", type=Path, help="AutoCAD DWTテンプレート（任意）")
    dwg.add_argument("--attach", action="store_true", help="起動中のAutoCADを使って新規図面を作成")

    options = parser.parse_args()
    try:
        if options.command == "export":
            if options.from_review:
                return _resume_review_export(options)
            drawing = decode_drawing(_read(options.drawing))
            print(export_dwg(drawing, options.out, options.progid, options.template, attach=options.attach))
        elif options.command == "api-catalog":
            _write_json(search_methods(options.query, options.library), options.out)
        elif options.command == "compile-activex":
            _write_json(compile_com_script(_read(options.file)), options.out)
        elif options.command == "run-activex":
            if options.report is not None and (options.report.exists() or not options.report.parent.is_dir()):
                raise DrawingError("結果JSONの出力先には既存フォルダ内の新しいファイル名を指定してください。")
            drawing = decode_drawing(_read(options.drawing))
            program = compile_com_program(drawing)
            _write_json(run_in_autocad(program, options.progid, active_drawing=options.active_drawing), options.report)
        elif options.command == "engineering-catalog":
            _write_json(engineering_catalog(), options.out)
        elif options.command == "groq-beam":
            return _run_groq_beam(options)
        elif options.command == "beam-order":
            if options.out and options.out.exists():
                raise DrawingError(f"出力ファイルが既にあります。別の名前を指定してください。{options.out}")
            draft = draft_beam_order(
                _read(options.file), options.model, timeout=options.timeout,
                progress=lambda message: print(message, file=sys.stderr, flush=True),
            )
            _write_json(draft, options.out)
        elif options.command == "beam-design":
            destinations = [path.resolve() for path in (options.out, options.report) if path is not None]
            if len(destinations) != len(set(destinations)) or any(
                path.exists() or not path.parent.is_dir() for path in destinations
            ):
                raise DrawingError("出力先には既存フォルダ内の異なる新しいファイル名を指定してください。")
            values = json.loads(_read(options.parameters), object_pairs_hook=_unique_keys, parse_float=Decimal)
            report, drawing = _select_beam(values, options.compare_sections, _load_stock(options.stock))
            _write_json(report, options.report)
            if drawing is not None and options.out is not None:
                _write_json(drawing, options.out)
            if drawing is None:
                return 3
        elif options.command == "catalog":
            _write_json(catalog(), options.out)
        elif options.command == "compile-script":
            _write_json(compile_script(_read(options.file)), options.out)
        elif options.command == "robot-design":
            return _run_robot_design(options, json.loads(_read(options.task), object_pairs_hook=_unique_keys))
        elif options.command == "groq-robot":
            return _run_robot_order(options)
        elif options.command == "groq-design-review":
            return _run_design_review(options)
        elif options.command == "groq-detail":
            if options.web:
                from .detail_web import serve_detail

                return serve_detail(_run_model_detail, options)
            return _run_model_detail(options)
        elif options.command == "robot":
            values = json.loads(_read(options.parameters), object_pairs_hook=_unique_keys)
            model = build_arm(ArmSpec.load(values))
            if options.report and options.out and options.report.absolute() == options.out.absolute():
                raise DrawingError("作図JSONと座標レポートを異なるファイルに保存してください。")
            _write_json(model.program, options.out)
            if options.report:
                _write_json(model.report, options.report)
        elif options.command == "validate":
            drawing = decode_drawing(_read(options.drawing))
            if drawing["schema_version"] == 3:
                result = compile_com_program(drawing).summary()
            elif drawing["schema_version"] == 2:
                result = compile_program(drawing).summary()
            else:
                result = {"schema_version": 1, "units": drawing["units"], "template": drawing["template"], "valid": True}
            _write_json(result)
        else:
            order = _read(options.file) if options.file else options.text
            analysis = Lexicon.load().analyze(order)
            if options.command == "analyze":
                _write_json(analysis.as_dict())
            else:
                _write_json(compile_order(analysis), options.out)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
