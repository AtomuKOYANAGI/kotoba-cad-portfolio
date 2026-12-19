"""AutodeskのActiveXリファレンスに基づくWindows用DWG出力。"""

from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import sys
from time import monotonic, sleep

from .activex_program import ActiveXProgram
from .com_executor import execute_document
from .com_program import compile_com_program
from .program import compile_program
from .drawing import Circle, DrawingError, Entity, Polyline, build_entities


_AUTOCAD_PROGID = "AutoCAD.Application"
_VERSIONED_PROGID = re.compile(r"AutoCAD\.Application\.(\d+)(?:\.(\d+))?", re.IGNORECASE)
_CONNECTION_ERRORS = {0x800401F3, 0x80040154, 0x800401E3}  # Bad ProgID, unregistered class, not in ROT.


def _registered_autocad_versions() -> list[str]:
    import winreg

    versions = {}
    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "") as classes:
        for index in range(winreg.QueryInfoKey(classes)[0]):
            try:
                name = winreg.EnumKey(classes, index)
            except OSError:
                break
            match = _VERSIONED_PROGID.fullmatch(name)
            if match:
                versions[name] = tuple(int(part or 0) for part in match.groups())
    return sorted(versions, key=versions.get, reverse=True)


_BUSY_SECONDS = 60  # AutoCADが処理中で呼び出しを断る間、待ち続ける上限
_BUSY_RESULTS = {0x80010001, 0x8001010A}  # RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER


def _when_ready(call, com_error, *, limit=_BUSY_SECONDS, pause=0.25):
    """AutoCADが処理中で断った呼び出しを、少し待って再試行する。

    新規図面を作った直後のAutoCADは、プロパティの参照も拒否することがある。
    pywin32の動的ディスパッチでは、拒否が AttributeError（"<unknown>.Count" など）として現れる。
    """
    deadline = monotonic() + limit
    while True:
        try:
            return call()
        except (AttributeError, com_error) as error:
            result = error.args[0] if isinstance(error, com_error) and error.args else None
            # Python側の属性の誤り（"... object has no attribute ..."）は待っても直らないので再試行しない。
            busy = (isinstance(error, AttributeError) and "object has no attribute" not in str(error)) or (
                isinstance(result, int) and (result & 0xffffffff) in _BUSY_RESULTS
            )
            if not busy or monotonic() >= deadline:
                raise
        sleep(pause)


def _wait_until_idle(app, com_error, *, limit=_BUSY_SECONDS, pause=0.25):
    """コマンドや図面作成が終わり、AutoCADが次の呼び出しを受け付けるまで待つ。"""
    deadline = monotonic() + limit
    while not _when_ready(lambda: app.GetAcadState().IsQuiescent, com_error, limit=limit, pause=pause):
        if monotonic() >= deadline:
            raise DrawingError(f"AutoCADが {limit} 秒以内に操作を受け付ける状態になりませんでした。")
        sleep(pause)


def _connect_autocad(progid, attach, com, dispatch, com_error):
    def connect(name):
        if attach:
            running = com.GetActiveObject(name)
            return dispatch(running.QueryInterface(com.IID_IDispatch))
        return dispatch(name)

    if progid is not None:
        return connect(progid)

    attempts = []

    def try_connect(name):
        try:
            return connect(name)
        except com_error as error:
            result = error.args[0]
            if not isinstance(result, int) or (result & 0xffffffff) not in _CONNECTION_ERRORS:
                raise
            attempts.append(f"{name} (0x{result & 0xffffffff:08X})")
            return None

    app = try_connect(_AUTOCAD_PROGID)
    if app is not None:
        return app
    versions = []
    with suppress(OSError):
        versions = _registered_autocad_versions()
    for name in versions:
        app = try_connect(name)
        if app is not None:
            return app
    action = "起動中のAutoCADに接続できませんでした。" if attach else "AutoCADを起動できませんでした。"
    raise DrawingError(f"{action} 試したProgID {', '.join(attempts)}")


# Autodesk AutoCAD 2026 ActiveX の引数型を使用する。
# AddCircle: GUID-837C702F-91A7-445B-8713-3099B94664BE
# AddLightWeightPolyline: GUID-2003E0A1-5FB5-48A7-8CDA-2804F7C61C1C
# SaveAs: GUID-ED0D0B02-25FC-4ED2-9DEE-2B0C9AA9416A
def _create_entities(model_space, entities: tuple[Entity, ...], double_array) -> None:
    for entity in entities:
        if isinstance(entity, Circle):
            x, y = entity.center
            model_space.AddCircle(double_array((x, y, 0.0)), entity.radius)
        elif isinstance(entity, Polyline):
            xy = tuple(coordinate for vertex in entity.vertices for coordinate in vertex)
            polyline = model_space.AddLightWeightPolyline(double_array(xy))
            polyline.Elevation = 0.0
            polyline.Closed = True


@contextmanager
def _reserve_output(output: Path):
    lock_path = output.with_name(f".{output.name}.cad-order.lock")
    delete_on_close = getattr(os, "O_TEMPORARY", 0)
    try:
        lock = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | delete_on_close, 0o600)
    except FileExistsError as error:
        raise DrawingError(f"同じ出力先へのDWG保存が進行中です。{output}") from error
    try:
        yield
    finally:
        os.close(lock)
        if not delete_on_close:
            lock_path.unlink()


def _require_new_output(output: Path) -> None:
    if os.path.lexists(output):
        raise DrawingError(f"出力先に既にファイルがあります。{output}")


def _document_key(doc):
    return doc.HWND, doc.Name.casefold()


def _open_documents(documents):
    count = documents.Count
    opened = {}
    for index in range(count):
        doc = documents.Item(index)
        opened[_document_key(doc)] = doc
    if len(opened) != count or documents.Count != count:
        raise DrawingError("開いているAutoCAD図面を一意に識別できませんでした。")
    return opened


def _new_drawing(app, template, com_error):
    documents = app.Documents
    unavailable = (AttributeError, com_error, DrawingError)
    before = None
    with suppress(*unavailable):
        before = _open_documents(documents)
    added = documents.Add(str(template.resolve())) if template else documents.Add()
    try:
        return added, added.ModelSpace
    except (AttributeError, com_error) as error:
        if before is None:
            raise DrawingError(f"作成した図面のモデル空間を取得できませんでした。{error}") from error
        last_error = error

    added_key = None
    with suppress(AttributeError, com_error):
        added_key = _document_key(added)
    deadline = monotonic() + 3
    while True:
        try:
            after = _open_documents(documents)
            new_keys = after.keys() - before.keys()
            if before.keys() <= after.keys() and len(new_keys) == 1:
                key = new_keys.pop()
                if added_key is None or added_key == key:
                    doc = after[key]
                    try:
                        return doc, doc.ModelSpace
                    except (AttributeError, com_error):
                        active = app.ActiveDocument
                        if _document_key(active) == key:
                            return active, active.ModelSpace
        except unavailable as error:
            last_error = error
        if monotonic() >= deadline:
            raise DrawingError(f"新しく作成した図面のモデル空間を確認できませんでした。{last_error}") from last_error
        sleep(0.15)


def _find_open_dwg(app, path):
    target = os.path.normcase(os.path.abspath(path))
    documents = app.Documents
    for index in range(documents.Count):
        document = documents.Item(index)
        filename = document.FullName
        if Path(filename).is_absolute() and os.path.normcase(os.path.abspath(filename)) == target:
            return document
    return None


def reopen_dwg(path, progid):
    """Show a saved drawing in the running AutoCAD instance."""
    try:
        import pythoncom
        import pywintypes
        from win32com.client.dynamic import Dispatch
    except ImportError as error:
        raise DrawingError("Windows側のPythonにpywin32をインストールしてください。") from error
    pythoncom.CoInitialize()
    try:
        app = _connect_autocad(progid, True, pythoncom, Dispatch, pywintypes.com_error)
        app.Documents.Open(str(path.absolute()))
    except (AttributeError, pywintypes.com_error) as error:
        raise DrawingError(f"更新したDWGを開けませんでした。{error}") from error
    finally:
        pythoncom.CoUninitialize()


def export_dwg(
    drawing: dict, output: Path, progid: str | None, template: Path | None = None, *, attach: bool = False,
    keep_open: bool = False,
    closed_source: Path | None = None,
) -> Path:
    version = drawing.get("schema_version") if isinstance(drawing, dict) else None
    program = compile_program(drawing) if version == 2 else None
    automation = compile_com_program(drawing) if version == 3 else None
    entities = () if program or automation else build_entities(drawing)
    if sys.platform != "win32":
        raise DrawingError("DWGの生成はAutoCADが入ったWindowsで実行してください。")
    output = output.absolute()
    if output.suffix.lower() != ".dwg" or not output.parent.is_dir():
        raise DrawingError("存在するフォルダ内の.dwgファイル名を指定してください。")
    _require_new_output(output)
    if template is not None and (template.suffix.lower() != ".dwt" or not template.is_file()):
        raise DrawingError("AutoCADテンプレートは既存の.dwtファイルを指定してください。")

    try:
        import pythoncom
        import pywintypes
        from win32com.client import VARIANT
        from win32com.client.dynamic import Dispatch
    except ImportError as error:
        raise DrawingError("Windows側のPythonにpywin32をインストールしてください。") from error

    def double_array(values: tuple[float, ...]):
        return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(map(float, values)))

    pythoncom.CoInitialize()
    try:
        with _reserve_output(output):
            _require_new_output(output)
            app = _connect_autocad(progid, attach, pythoncom, Dispatch, pywintypes.com_error)
            if closed_source is not None and _find_open_dwg(app, closed_source) is not None:
                raise DrawingError(f"同じファイルに保存するには、AutoCADでこの図面を閉じてください。{closed_source}")
            doc, model_space = _new_drawing(app, template, pywintypes.com_error)
            save_attempted = False
            try:
                _wait_until_idle(app, pywintypes.com_error)
                if not automation and _when_ready(lambda: model_space.Count, pywintypes.com_error) != 0:
                    raise DrawingError("作図用にモデル空間が空のDWTファイルを指定してください。")
                doc.SetVariable("INSUNITS", VARIANT(pythoncom.VT_I2, 4))
                if automation:
                    execute_document(automation, app, doc, pythoncom, VARIANT, pywintypes.com_error, Dispatch)
                elif program:
                    executor = ActiveXProgram(
                        doc, double_array,
                        lambda values: VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, values),
                        lambda: VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False),
                        pywintypes.com_error,
                        integer_array=lambda values: VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I2, values),
                        null_dispatch=lambda: VARIANT(pythoncom.VT_DISPATCH, None),
                    )
                    expected_count = executor.execute(program)
                    if any(program.results[ref] in {"solid", "mesh", "surface", "block", "group"} for ref in program.outputs):
                        viewport = doc.ActiveViewport
                        viewport.Direction = double_array((1.0, -1.0, 1.0))
                        doc.ActiveViewport = viewport
                    doc.Activate()
                    app.ZoomExtents()
                else:
                    _create_entities(model_space, entities, double_array)
                    expected_count = len(entities)
                if not automation and model_space.Count != expected_count:
                    raise DrawingError("AutoCADから返された図形数が予定と一致しません。")
                _require_new_output(output)
                # AutoCADの最近使ったファイルに最終パスが記録されるよう、その名前で保存する。
                save_attempted = True
                doc.SaveAs(str(output))
            except BaseException:
                with suppress(AttributeError, pywintypes.com_error):
                    doc.Close(False)
                if save_attempted:
                    output.unlink(missing_ok=True)
                raise
            if not keep_open:
                # Confirm the saved file even when AutoCAD leaves the document open.
                with suppress(AttributeError, pywintypes.com_error):
                    doc.Close(False)
            if closed_source is not None:
                staged_doc = _find_open_dwg(app, output)
                if staged_doc is not None:
                    staged_doc.Close(False)
                if _find_open_dwg(app, closed_source) is not None:
                    raise DrawingError(f"更新対象の図面が開かれました。閉じてからもう一度実行してください。{closed_source}")
            with output.open("rb") as stream:
                valid_header = stream.read(6).startswith(b"AC10")
            if not valid_header:
                output.unlink()
                raise DrawingError("保存されたファイルのDWGヘッダーを確認できませんでした。")
    except (AttributeError, pywintypes.com_error) as error:
        raise DrawingError(f"AutoCAD ActiveX呼び出しに失敗しました。{error}") from error
    finally:
        pythoncom.CoUninitialize()
    return output
