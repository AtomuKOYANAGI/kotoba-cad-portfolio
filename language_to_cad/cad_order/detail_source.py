"""Find the design revision associated with a saved DWG."""

from contextlib import suppress
from hashlib import sha256
import json
from os.path import abspath, normcase
from pathlib import Path, PureWindowsPath

from .drawing import DrawingError, _unique_keys


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_keys)


def _sha256(path):
    digest = sha256()
    with path.open("rb") as stream:
        header = stream.read(6)
        if not header.startswith(b"AC10"):
            raise DrawingError(f"DWGヘッダーを確認できませんでした。{path}")
        digest.update(header)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def record_dwg_files(report):
    """Record the contents associated with each saved view."""
    fingerprints = {}
    for view, filename in report["dwg_export"]["files"].items():
        with suppress(OSError, DrawingError):
            fingerprints[view] = _sha256(Path(filename))
    if fingerprints:
        report["dwg_sha256"] = fingerprints


def _linked_report(data):
    if not isinstance(data, dict):
        return {}, {}
    evaluation, export = data.get("evaluation"), data.get("dwg_export")
    if (not isinstance(evaluation, dict) or evaluation.get("status") != "pass"
            or not evaluation.get("drawings") or not isinstance(export, dict)):
        return {}, {}
    files, hashes = export.get("files"), data.get("dwg_sha256", {})
    if not isinstance(files, dict) or not isinstance(hashes, dict):
        return {}, {}
    return {view: name for view, name in files.items() if isinstance(name, str)}, hashes


def _link_rank(source, digest, data):
    files, hashes = _linked_report(data)
    rank, mismatch = 0, 0
    source_path = normcase(abspath(source))
    for view, filename in files.items():
        expected = hashes.get(view)
        exact = normcase(abspath(filename)) == source_path
        same_name = PureWindowsPath(filename).name.casefold() == source.name.casefold()
        path_rank = 2 if exact else int(same_name)
        if expected:
            if digest == expected:
                rank = 3
            elif path_rank:
                mismatch = max(mismatch, path_rank)
        else:
            rank = max(rank, path_rank)
    return rank, mismatch


def _changed_dwg(source):
    return DrawingError(
        f"保存時のレポートとDWGの内容が一致しません。{source}\n"
        "保存時のレポートをもとに更新する場合は --source-report と --rebuild-from-report を指定してください。"
    )


def load_detail_source(source, chosen_report=None, *, rebuild_from_report=False):
    if rebuild_from_report and (chosen_report is None or source.suffix.casefold() != ".dwg"):
        raise DrawingError("保存時のレポートから再作図するには、DWGと --source-report を指定してください。")
    if source.suffix.casefold() != ".dwg":
        if chosen_report is not None:
            raise DrawingError("--source-report はDWGから詳しくするときに指定してください。")
        return _read_json(source), source
    if not source.is_file():
        raise DrawingError(f"指定したDWGが見つかりません。{source}")

    digest = _sha256(source)
    if chosen_report is not None:
        data = _read_json(chosen_report)
        files, hashes = _linked_report(data)
        if rebuild_from_report:
            rank, mismatch = _link_rank(source, digest, data)
            if not (rank or mismatch):
                raise DrawingError("指定レポートにこのDWGとの対応関係がありません。保存時のレポートを指定してください。")
        elif any(view in hashes for view in files) and digest not in (hashes.get(view) for view in files):
            raise _changed_dwg(source)
        return data, chosen_report

    stem = source.stem
    conventional = {source.with_name(f"{stem}-review.json")}
    if stem.endswith(("-pick", "-place")):
        conventional.add(source.with_name(f"{stem.rsplit('-', 1)[0]}-review.json"))
    candidates = []
    mismatch = 0
    for path in source.parent.glob("*.json"):
        if not path.is_file():
            continue
        try:
            data = _read_json(path)
        except (OSError, ValueError):
            continue
        rank, changed = _link_rank(source, digest, data)
        mismatch = max(mismatch, changed)
        if rank:
            candidates.append((rank, path in conventional, path, data))
    if not candidates:
        if mismatch:
            raise _changed_dwg(source)
        raise DrawingError("このDWGの作図レポートが見つかりません。保存時のJSONを同じフォルダに置くか、--source-report で指定してください。")
    best = max((rank, preferred) for rank, preferred, _, _ in candidates)
    if best[0] <= mismatch:
        raise _changed_dwg(source)
    selected = [(data, path) for rank, preferred, path, data in candidates if (rank, preferred) == best]
    if len(selected) != 1:
        raise DrawingError("DWGに対応するレポートが複数あります。--source-report で使用する版を指定してください。")
    return selected[0]
