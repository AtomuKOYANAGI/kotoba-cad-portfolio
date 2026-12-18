"""Keep a resumable detail review bound to the version that was reviewed."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .autocad import _reserve_output
from .detail_source import _sha256
from .drawing import DrawingError, _unique_keys


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


class DetailDraft:
    def __init__(self, path, source, data, *, protected_paths, dwg_hash=None):
        if path.suffix.casefold() != ".json" or path.is_symlink() or not path.parent.is_dir():
            raise DrawingError("作業メモは既存フォルダ内の .json ファイル名を指定してください。")
        self.path = path.resolve()
        if any(self.path == path.resolve() or (self.path.exists() and path.exists() and self.path.samefile(path))
               for path in protected_paths if path is not None):
            raise DrawingError("作業メモは元データ・仕様・出力先と異なるファイル名を指定してください。")
        self.source = str(source.resolve())
        if dwg_hash is None and source.suffix.casefold() == ".dwg":
            dwg_hash = _sha256(source)
        self.base = sha256(_encode({"data": data, "dwg_hash": dwg_hash})).hexdigest()
        self._previous = self.path.read_bytes() if self.path.exists() else None
        self.state = None
        if self._previous is None:
            return
        try:
            record = json.loads(self._previous, object_pairs_hook=_unique_keys)
            if (not isinstance(record, dict) or record.get("detail_draft_version") != 1
                    or "state" not in record):
                raise ValueError
            if record.get("source") != self.source:
                raise DrawingError("この作業メモは別の元データに対応しています。")
            state = record["state"]
            if state is None:
                return
            if record.get("base") != self.base:
                raise DrawingError("元データが作業メモ保存時から変わりました。別名の作業メモを指定してください。")
            required = {"request", "spec", "delegated", "conversation", "review"}
            if (not isinstance(state, dict) or not required <= state.keys() <= required | {"patches", "pending"}
                    or not isinstance(state["request"], str) or type(state["delegated"]) is not bool
                    or not isinstance(state["conversation"], list)
                    or any(not isinstance(turn, dict) for turn in state["conversation"])
                    or (state["spec"] is not None and not isinstance(state["spec"], dict))
                    or (state["review"] is not None and not isinstance(state["review"], list))
                    or ("patches" in state and not isinstance(state["patches"], list))
                    or type(state.get("pending", False)) is not bool):
                raise ValueError
            self.state = state
        except DrawingError:
            raise
        except (ValueError, RecursionError) as error:
            raise DrawingError(f"詳細化の作業メモを読み込めません。{path}") from error

    def save(self, request, spec, delegated, conversation, review, *, patches=None, pending=False):
        state = {"request": request, "spec": spec, "delegated": delegated,
                 "conversation": conversation, "review": review}
        if patches is not None:
            state.update(patches=patches, pending=pending)
        self._write(state)

    def complete(self):
        self._write(None)

    def _write(self, state):
        record = _encode({"detail_draft_version": 1, "source": self.source, "base": self.base, "state": state}) + b"\n"
        if record == self._previous:
            return
        with _reserve_output(self.path):
            current = self.path.read_bytes() if self.path.exists() else None
            if self.path.is_symlink() or current != self._previous:
                raise DrawingError("作業メモが別の処理で更新されました。")
            temporary = None
            try:
                with NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(record)
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            self._previous = record
