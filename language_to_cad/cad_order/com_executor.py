"""Execute explicit JSON ActiveX steps against Windows IDispatch objects."""

from contextlib import suppress
from datetime import date
from decimal import Decimal
import math
import sys

from .com_program import ComProgram
from .drawing import DrawingError


def _dispatch(value):
    return getattr(value, "_oleobj_", value)


def _is_dispatch(value) -> bool:
    return callable(getattr(value, "GetIDsOfNames", None)) and callable(getattr(value, "Invoke", None))


def _serialize_value(value):
    if value is None or type(value) in (str, int, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {"number": str(value)}
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {"hex": value.hex()}
    if isinstance(value, (tuple, list)):
        return [_serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _serialize_value(item) for key, item in value.items()}
    return {"python_type": type(value).__name__}


class DispatchExecutor:
    def __init__(self, com, variant, com_error):
        self.com = com
        self.variant = variant
        self.com_error = com_error
        self.flags = {
            "call": com.DISPATCH_METHOD,
            "get": com.DISPATCH_PROPERTYGET,
            "put": com.DISPATCH_PROPERTYPUT,
            "putref": com.DISPATCH_PROPERTYPUTREF,
        }

    def _target(self, value, interface):
        target = _dispatch(value)
        if not _is_dispatch(target):
            if not callable(getattr(target, "QueryInterface", None)):
                raise DrawingError("操作対象はActiveXのCOMオブジェクトである必要があります。")
            target = target.QueryInterface(self.com.IID_IDispatch)
        if not interface:
            return target
        info = target.GetTypeInfo()
        names = {candidate.casefold() for candidate in (interface, "IAcad" + interface, "Acad" + interface)}
        if info.GetDocumentation(-1)[0].casefold() in names:
            return target
        library, _ = info.GetContainingTypeLib()
        for index in range(library.GetTypeInfoCount()):
            if library.GetDocumentation(index)[0].casefold() in names:
                attributes = library.GetTypeInfo(index).GetTypeAttr()
                dispatchable = attributes.typekind == self.com.TKIND_DISPATCH or (
                    attributes.typekind == self.com.TKIND_INTERFACE and attributes.wTypeFlags & self.com.TYPEFLAG_FDUAL
                )
                if dispatchable:
                    return target.QueryInterface(attributes.iid, self.com.IID_IDispatch)
        raise DrawingError(f"現在のCOMタイプライブラリに指定のインターフェースがありません。{interface}")

    def _argument(self, value, variables, by_ref):
        if isinstance(value, list):
            return tuple(self._argument(item, variables, by_ref) for item in value)
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            current = variables[value["$ref"]]
            for index in value.get("index", []):
                if not isinstance(current, (tuple, list)) or index >= len(current):
                    raise DrawingError(f"参照先の配列に指定された要素がありません。{value['$ref']}[{index}]")
                current = current[index]
            return current
        if "$missing" in value:
            return self.com.Missing
        variant_type = 0
        for keyword in value["$variant"].split("|"):
            variant_type |= getattr(self.com, "VT_" + keyword)
        initial = self._argument(value["value"], variables, by_ref)
        if variant_type & self.com.VT_ARRAY and not isinstance(initial, (list, tuple, bytes)):
            raise DrawingError("VARIANTのARRAY型には配列を渡してください。")
        argument = self.variant(variant_type, initial)
        if "out" in value:
            by_ref[value["out"]] = argument
        return argument

    def _inspect(self, target, dispid, member):
        result = {"member": member, "dispid": dispid}
        with suppress(self.com_error):
            info = target.GetTypeInfo()
            result["interface"] = info.GetDocumentation(-1)[0]
            result["iid"] = str(info.GetTypeAttr().iid)
            binder = info.GetTypeComp()
            signatures = []
            for operation, flag in self.flags.items():
                try:
                    kind, descriptor = binder.Bind(member, flag)
                except self.com_error:
                    continue
                if kind == self.com.DESCKIND_FUNCDESC:
                    signatures.append({
                        "op": operation, "arg_descriptors": _serialize_value(descriptor.args),
                        "return_descriptor": _serialize_value(descriptor.rettype),
                        "optional_args": descriptor.cParamsOpt,
                    })
            result["signatures"] = signatures
        return result

    def execute(self, program: ComProgram, variables: dict) -> dict:
        # References are kept until execution and report collection have completed.
        variables = dict(variables)
        result_ids = {}
        for index, step in enumerate(program.steps, 1):
            by_ref = {}
            try:
                target = self._target(variables[step.target], step.interface)
                dispid = target.GetIDsOfNames(step.member)
                if step.op == "inspect":
                    result = self._inspect(target, dispid, step.member)
                else:
                    args = [self._argument(arg, variables, by_ref) for arg in step.args]
                    flags = self.flags[step.op]
                    # Item is documented as a method but can be an indexed property in COM.
                    if step.op == "call" and step.member.casefold() == "item":
                        flags |= self.flags["get"]
                    result = target.Invoke(dispid, 0, flags, step.op in {"call", "get"}, *args)
                if step.result is not None:
                    result_ids[step.result] = variables[step.result] = result
                for name, argument in by_ref.items():
                    result_ids[name] = variables[name] = argument.value
            except (self.com_error, DrawingError, TypeError, ValueError, OverflowError) as error:
                raise DrawingError(f"ActiveX操作 {index}（{step.target}.{step.member}）で失敗しました。{error}") from error
        return {"completed_steps": len(program.steps), "results": _serialize_value(result_ids)}


def execute_document(program: ComProgram, app, doc, com, variant, com_error, dispatch) -> dict:
    roots = {
        "app": app, "document": doc,
        "model_space": _dispatch(doc.ModelSpace), "paper_space": _dispatch(doc.PaperSpace),
    }
    for name, progid in program.objects.items():
        try:
            roots[name] = _dispatch(dispatch(progid))
        except com_error as error:
            raise DrawingError(f"COMオブジェクト {name}（{progid}）を起動できません。{error}") from error
    return DispatchExecutor(com, variant, com_error).execute(program, roots)


def run_in_autocad(program: ComProgram, progid: str, *, active_drawing: bool = False) -> dict:
    if sys.platform != "win32":
        raise DrawingError("ActiveXの実行には対象製品がインストールされたWindowsが必要です。")
    try:
        import pythoncom
        import pywintypes
        from win32com.client import VARIANT
        from win32com.client.dynamic import Dispatch
    except ImportError as error:
        raise DrawingError("Windows側のPythonにpywin32をインストールしてください。") from error

    pythoncom.CoInitialize()
    app = doc = None
    try:
        if active_drawing:
            running_object = pythoncom.GetActiveObject(progid)
            app = Dispatch(running_object.QueryInterface(pythoncom.IID_IDispatch))
        else:
            app = Dispatch(progid)
        doc = app.ActiveDocument if active_drawing else app.Documents.Add()
        return execute_document(program, app, doc, pythoncom, VARIANT, pywintypes.com_error, Dispatch)
    except pywintypes.com_error as error:
        raise DrawingError(f"AutoCAD ActiveXセッションで失敗しました。{error}") from error
    finally:
        doc = app = None
        pythoncom.CoUninitialize()
