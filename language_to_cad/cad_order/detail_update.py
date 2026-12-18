"""Replace a single DWG and its revision report with recovery copies."""

from dataclasses import dataclass
import json
from os import replace
from pathlib import Path, PureWindowsPath
from shutil import copy2
from tempfile import TemporaryDirectory, mkdtemp

from .autocad import _reserve_output
from .detail_source import _linked_report, _sha256
from .drawing import DrawingError, _unique_keys


@dataclass(frozen=True)
class DetailUpdate:
    source: Path
    source_report: Path
    report: Path
    view: str
    source_hash: str
    report_bytes: bytes


def prepare_update(source, source_report, data, *, rebuild_from_report=False):
    source, source_report = source.resolve(), source_report.resolve()
    digest = _sha256(source)
    report_bytes = source_report.read_bytes()
    if json.loads(report_bytes.decode("utf-8-sig"), object_pairs_hook=_unique_keys) != data:
        raise DrawingError("読み込み中にレポートが更新されました。もう一度実行してください。")
    files, hashes = _linked_report(data)
    if isinstance(data.get("evaluation"), dict):
        drawings = data["evaluation"].get("drawings", {})
    else:
        drawings = {"initial": data}
    matched = [view for view in files if hashes.get(view) == digest]
    if len(matched) != 1:
        same_path = [view for view, path in files.items() if Path(path).resolve() == source]
        identified = same_path or [
            view for view, path in files.items() if PureWindowsPath(path).name.casefold() == source.name.casefold()
        ]
        matched = [
            view for view in identified
            if rebuild_from_report or not hashes.get(view) or hashes[view] == digest
        ]
    if len(matched) == 1 and matched[0] in drawings:
        view = matched[0]
    elif set(drawings) == {"initial"} and not files and not rebuild_from_report:
        view = "initial"
    else:
        raise DrawingError("同じファイルとして更新する図面をレポートから特定できませんでした。")
    if files.keys() == {view} and source_report.parent == source.parent:
        report = source_report
    else:
        report = source.with_name(f"{source.stem}-review.json")
        if report == source_report:
            report = source.with_name(f"{source.stem}-detail-review.json")
        if report.exists() or report.is_symlink():
            raise DrawingError(f"詳細版のレポートと同じ名前のファイルが既にあります。{report}")
    return DetailUpdate(source, source_report, report, view, digest, report_bytes)


def _confirm_source(update):
    if _sha256(update.source) != update.source_hash or update.source_report.read_bytes() != update.report_bytes:
        raise DrawingError("詳細化の途中で元のDWGまたはレポートが更新されました。最新の版からやり直してください。")
    if update.report != update.source_report and (update.report.exists() or update.report.is_symlink()):
        raise DrawingError(f"詳細版のレポートと同じ名前のファイルが既にあります。{update.report}")


def save_detail_update(update, report, *, export):
    """Stage and verify output before replacing live files."""
    with _reserve_output(update.source), _reserve_output(update.report):
        _confirm_source(update)
        with TemporaryDirectory(prefix=".detail-work-", dir=update.source.parent, ignore_cleanup_errors=True) as scratch:
            staged_dwg = Path(scratch) / "detail.dwg"
            staged_report = Path(scratch) / "review.json"
            drawing = report["evaluation"]["drawings"][update.view]
            export(drawing, staged_dwg)
            new_hash = _sha256(staged_dwg)
            _confirm_source(update)
            backup = Path(mkdtemp(prefix=".detail-backup-", dir=update.source.parent))
            original_dwg = backup / update.source.name
            original_report = backup / update.source_report.name
            copy2(update.source, original_dwg)
            copy2(update.source_report, original_report)
            if _sha256(original_dwg) != update.source_hash or original_report.read_bytes() != update.report_bytes:
                raise DrawingError("復元用のコピーと元の版が一致しません。最新の版からやり直してください。")
            report["dwg_export"] = {"status": "saved", "files": {update.view: str(update.source)}}
            report["dwg_sha256"] = {update.view: new_hash}
            report["backup"] = {"dwg": str(original_dwg), "report": str(original_report)}
            with staged_report.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
            _confirm_source(update)
            try:
                replace(staged_dwg, update.source)
            except OSError as error:
                raise DrawingError(f"DWGを差し替えられませんでした。図面を閉じた状態で再実行してください。{error}") from error
            try:
                replace(staged_report, update.report)
            except OSError as error:
                try:
                    replace(copy2(original_dwg, Path(scratch) / "restore.dwg"), update.source)
                except OSError as rollback_error:
                    raise DrawingError(f"レポートの更新とDWGの復元に失敗しました。復元用ファイル {backup}。{rollback_error}") from error
                raise DrawingError(f"レポートを更新できなかったため、DWGを元の版に戻しました。{error}") from error
