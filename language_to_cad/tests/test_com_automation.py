from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from cad_order import autocad, com_executor
from cad_order.com_catalog import reference, search_methods
from cad_order.com_executor import DispatchExecutor
from cad_order.com_program import compile_com_program, compile_com_script
from cad_order.drawing import DrawingError, decode_drawing


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class FakeComError(Exception):
    pass


class FakeVariant:
    def __init__(self, variant_type, value):
        self.varianttype = variant_type
        self.value = value


IDLE = SimpleNamespace(IsQuiescent=True)


def idle_state():
    return IDLE


COM = SimpleNamespace(
    DISPATCH_METHOD=1, DISPATCH_PROPERTYGET=2, DISPATCH_PROPERTYPUT=4, DISPATCH_PROPERTYPUTREF=8,
    VT_ARRAY=8192, VT_BYREF=16384, VT_R8=5, VT_VARIANT=12, Missing=object(),
    IID_IDispatch="IDispatch", TKIND_INTERFACE=3, TKIND_DISPATCH=4, TYPEFLAG_FDUAL=64,
    DESCKIND_FUNCDESC=1, DESCKIND_NONE=0,
)


class FakeDispatch:
    def __init__(self, methods):
        self.methods = methods
        self.calls = []

    def GetIDsOfNames(self, name):
        if name not in self.methods:
            raise FakeComError(f"unknown {name}")
        return name

    def Invoke(self, dispid, locale, flags, result_wanted, *args):
        self.calls.append((dispid, flags, result_wanted, args))
        return self.methods[dispid](*args)


class ComAutomationTest(unittest.TestCase):
    def execute(self, steps, **roots):
        return DispatchExecutor(COM, FakeVariant, FakeComError).execute(
            compile_com_program({"schema_version": 3, "steps": steps}), roots,
        )

    def test_all_documented_methods_validate_and_dispatch_by_name(self):
        catalog = reference()
        entries = catalog["methods"]
        self.assertEqual(len({m["name"].casefold() for m in entries}), 1153)
        self.assertEqual(sum(len(m["declarations"]) for m in entries), 1536)
        counts = Counter()
        for method in entries:
            self.assertTrue(all(item["owners"] and item["syntax"] and item["source"] for item in method["declarations"]))
            counts.update({item["library"] for item in method["declarations"]})
        self.assertEqual(counts, {"AutoCAD": 486, "AcadmAuto": 193, "SymBBAuto": 323, "GEAuto": 180})
        names = [m["name"] for m in entries]
        self.assertEqual(set(names), {m["name"] for m in search_methods()["methods"]})
        target = FakeDispatch({name: lambda: None for name in names})
        result = self.execute([{"op": "call", "target": "app", "member": name} for name in names], app=target)
        self.assertEqual(result["completed_steps"], 1153)
        self.assertEqual([name for name, *_ in target.calls], names)

    def test_catalog_keeps_same_name_in_separate_libraries_and_can_search_japanese(self):
        for library in ("AutoCAD", "AcadmAuto", "SymBBAuto", "GEAuto"):
            result = search_methods("add", library)
            self.assertTrue(result["methods"])
            self.assertTrue(all(d["library"] == library for m in result["methods"] for d in m["declarations"]))
        self.assertEqual(search_methods("部品リストを出力")["methods"][0]["name"], "ExportPartList")

    def test_roundtrip_examples_and_references_arrays_out_values_and_update(self):
        for file in EXAMPLES.glob("activex/*.commands.txt"):
            with self.subTest(file=file.name):
                self.assertEqual(
                    compile_com_script(file.read_text(encoding="utf-8")),
                    decode_drawing(file.with_suffix("").with_suffix(".json").read_text(encoding="utf-8")),
                )

        def bounding_box(minimum, maximum):
            self.assertEqual(minimum.varianttype, COM.VT_BYREF | COM.VT_VARIANT)
            minimum.value = (15., 10., 0.)
            maximum.value = (45., 40., 0.)

        circle = FakeDispatch({"GetBoundingBox": bounding_box, "Color": lambda _: None})

        def add_circle(array, radius):
            self.assertEqual(array.varianttype, COM.VT_ARRAY | COM.VT_R8)
            self.assertEqual(array.value, (30, 25, 0))
            self.assertEqual(radius, 15)
            return circle

        space = FakeDispatch({"AddCircle": add_circle, "AddLine": lambda a, b: None})
        app = FakeDispatch({"ZoomExtents": lambda: None})
        data = json.loads((EXAMPLES / "activex/basic.json").read_text())
        result = self.execute(data["steps"], model_space=space, app=app)
        self.assertEqual(result["results"]["maximum"], [45., 40., 0.])
        self.assertEqual(circle.calls[0][:3], ("Color", COM.DISPATCH_PROPERTYPUT, False))

    def test_inspect_and_switch_to_a_documented_dual_interface(self):
        attrs = SimpleNamespace(iid="BOM-IID", typekind=COM.TKIND_INTERFACE, wTypeFlags=COM.TYPEFLAG_FDUAL)
        descriptor = SimpleNamespace(args=((COM.VT_VARIANT, 1),), rettype=(COM.VT_R8, 0), cParamsOpt=1)
        info = SimpleNamespace(
            GetDocumentation=lambda index: ("IMcadBOMMgr2",),
            GetTypeAttr=lambda: attrs,
            GetTypeComp=lambda: SimpleNamespace(Bind=lambda name, flags: (
                (COM.DESCKIND_FUNCDESC, descriptor) if flags == COM.DISPATCH_METHOD else (COM.DESCKIND_NONE, None)
            )),
        )
        library = SimpleNamespace(
            GetDocumentation=lambda index: ("IMcadBOMMgr2",), GetTypeInfo=lambda index: info,
            GetTypeInfoCount=lambda: 1,
        )
        manager = FakeDispatch({"ExportPartList": lambda *args: None})
        manager.GetTypeInfo = lambda: info
        parent = FakeDispatch({})
        parent.GetTypeInfo = lambda: SimpleNamespace(
            GetDocumentation=lambda index: ("IMcadBOMMgr",), GetContainingTypeLib=lambda: (library, 0),
        )
        parent.QueryInterface = lambda iid, wrapper: manager if (iid, wrapper) == ("BOM-IID", "IDispatch") else None
        result = self.execute([
            {"op": "inspect", "target": "app", "member": "ExportPartList", "interface": "IMcadBOMMgr2", "result": "info"},
        ], app=parent)
        self.assertEqual(result["results"]["info"]["interface"], "IMcadBOMMgr2")
        self.assertEqual(result["results"]["info"]["signatures"][0]["optional_args"], 1)
        self.assertEqual(manager.calls, [])

    def test_invalid_method_library_references_and_args_fail_before_com(self):
        step = {"op": "call", "target": "model_space", "member": "AddCircle"}
        invalid = (
            {**step, "member": "NotAMethod"}, {**step, "library": "GEAuto"},
            {**step, "args": [{"$ref": "later"}]}, {**step, "args": [{"$ref": "app", "index": [True]}]},
            {**step, "args": [{"$variant": "ARRAY|POTATO", "value": []}]},
            {**step, "args": [{"$variant": "R8", "value": 2, "out": "bad"}]},
            {**step, "args": [float("nan")]},
        )
        for bad in invalid:
            with self.subTest(step=bad), self.assertRaisesRegex(DrawingError, "ActiveX操作 1"):
                compile_com_program({"schema_version": 3, "steps": [bad]})

    def test_com_error_stops_without_retry(self):
        def fail():
            raise FakeComError("failed")
        target = FakeDispatch({"Item": fail, "Add": lambda: None})
        with self.assertRaisesRegex(DrawingError, r"ActiveX操作 1.*app.Item"):
            self.execute([
                {"op": "call", "target": "app", "member": "Item"},
                {"op": "call", "target": "app", "member": "Add"},
            ], app=target)
        self.assertEqual(target.calls, [("Item", 3, True, ())])

    def test_running_autocad_is_queried_for_idispatch(self):
        progid = "AutoCAD.Application.26"
        application_dispatch = object()
        running_object = SimpleNamespace(QueryInterface=Mock(return_value=application_dispatch))
        com = SimpleNamespace(
            CoInitialize=Mock(), CoUninitialize=Mock(), VT_I2=2, IID_IDispatch=COM.IID_IDispatch,
            GetActiveObject=Mock(return_value=running_object),
        )
        new_document = SimpleNamespace(
            ModelSpace=SimpleNamespace(Count=0),
            SetVariable=Mock(),
            SaveAs=lambda path: Path(path).write_bytes(b"AC1032mock"),
            Close=Mock(),
        )
        active_document = object()
        app = SimpleNamespace(
            Documents=SimpleNamespace(Add=Mock(return_value=new_document)), ActiveDocument=active_document,
            GetAcadState=idle_state,
        )
        dispatch = Mock(return_value=app)
        modules = {
            "pythoncom": com,
            "pywintypes": SimpleNamespace(com_error=FakeComError),
            "win32com.client": SimpleNamespace(VARIANT=FakeVariant),
            "win32com.client.dynamic": SimpleNamespace(Dispatch=dispatch),
        }
        drawing = {"schema_version": 3, "steps": [{"op": "call", "target": "app", "member": "ZoomExtents"}]}

        with (
            TemporaryDirectory() as scratch,
            patch.object(autocad.sys, "platform", "win32"),
            patch.dict("sys.modules", modules),
        ):
            path = Path(scratch) / "part.dwg"
            with patch.object(autocad, "execute_document") as export_execute:
                self.assertEqual(autocad.export_dwg(drawing, path, progid, attach=True), path)
                self.assertIs(export_execute.call_args.args[2], new_document)
            with patch.object(com_executor, "execute_document") as active_execute:
                com_executor.run_in_autocad(compile_com_program(drawing), progid, active_drawing=True)
                self.assertIs(active_execute.call_args.args[2], active_document)

        app.Documents.Add.assert_called_once_with()
        self.assertEqual(com.GetActiveObject.call_args_list, [call(progid)] * 2)
        self.assertEqual(running_object.QueryInterface.call_args_list, [call(COM.IID_IDispatch)] * 2)
        self.assertEqual(dispatch.call_args_list, [call(application_dispatch)] * 2)

    def test_dwg_export_uses_registered_version_when_generic_progid_fails(self):
        application_dispatch = object()
        running = SimpleNamespace(QueryInterface=Mock(return_value=application_dispatch))
        com = SimpleNamespace(
            CoInitialize=Mock(), CoUninitialize=Mock(), VT_I2=2, IID_IDispatch=COM.IID_IDispatch,
            GetActiveObject=Mock(side_effect=[FakeComError(-2147221005, "Invalid class string", None, None), running]),
        )
        doc = SimpleNamespace(
            ModelSpace=SimpleNamespace(Count=0), SetVariable=Mock(), Close=Mock(),
            SaveAs=lambda path: Path(path).write_bytes(b"AC1032mock"),
        )
        app = SimpleNamespace(Documents=SimpleNamespace(Add=Mock(return_value=doc)), GetAcadState=idle_state)
        dispatch = Mock(return_value=app)
        modules = {
            "pythoncom": com,
            "pywintypes": SimpleNamespace(com_error=FakeComError),
            "win32com.client": SimpleNamespace(VARIANT=FakeVariant),
            "win32com.client.dynamic": SimpleNamespace(Dispatch=dispatch),
        }
        drawing = {"schema_version": 3, "steps": [{"op": "call", "target": "app", "member": "ZoomExtents"}]}
        with (
            TemporaryDirectory() as scratch,
            patch.object(autocad.sys, "platform", "win32"),
            patch.dict("sys.modules", modules),
            patch.object(autocad, "_registered_autocad_versions", return_value=["AutoCAD.Application.26"]),
            patch.object(autocad, "execute_document"),
        ):
            path = Path(scratch) / "part.dwg"
            self.assertEqual(autocad.export_dwg(drawing, path, None, attach=True), path)
            self.assertEqual(path.read_bytes(), b"AC1032mock")
        self.assertEqual(com.GetActiveObject.call_args_list, [call("AutoCAD.Application"), call("AutoCAD.Application.26")])
        app.Documents.Add.assert_called_once_with()

    def test_dwg_export_recovers_from_add_without_modelspace(self):
        class AddProxy:
            @property
            def ModelSpace(self):
                raise AttributeError("Add.ModelSpace")

        class Documents:
            def __init__(self, old, new):
                self.opened = [old]
                self.new = new

            @property
            def Count(self):
                return len(self.opened)

            def Item(self, index):
                return self.opened[index]

            def Add(self):
                self.opened.append(self.new)
                return AddProxy()

        old = SimpleNamespace(HWND=124, Name="existing.dwg", SaveAs=Mock(), Close=Mock())
        model_space = SimpleNamespace(Count=0)

        def add_box(center, length, width, height):
            model_space.Count += 1
            return SimpleNamespace(Volume=length * width * height)

        model_space.AddBox = Mock(side_effect=add_box)
        new = SimpleNamespace(
            HWND=125, Name="Drawing2.dwg", ModelSpace=model_space, SetVariable=Mock(),
            ActiveViewport=SimpleNamespace(), Activate=Mock(),
            SaveAs=Mock(side_effect=lambda path: Path(path).write_bytes(b"AC1032mock")), Close=Mock(),
        )
        app = SimpleNamespace(
            Documents=Documents(old, new), ActiveDocument=old, ZoomExtents=Mock(), GetAcadState=idle_state,
        )
        running = SimpleNamespace(QueryInterface=Mock(return_value=object()))
        modules = {
            "pythoncom": SimpleNamespace(CoInitialize=Mock(), CoUninitialize=Mock(), VT_I2=2,
                                         VT_ARRAY=8192, VT_R8=5, IID_IDispatch=COM.IID_IDispatch,
                                         GetActiveObject=Mock(return_value=running)),
            "pywintypes": SimpleNamespace(com_error=FakeComError),
            "win32com.client": SimpleNamespace(VARIANT=FakeVariant),
            "win32com.client.dynamic": SimpleNamespace(Dispatch=Mock(return_value=app)),
        }
        drawing = {
            "schema_version": 2, "units": "mm", "outputs": ["beam"],
            "operations": [{"id": "beam", "op": "box", "center": [90, 0, 0], "size": [180, 16, 16]}],
        }
        with (
            TemporaryDirectory() as scratch,
            patch.object(autocad.sys, "platform", "win32"),
            patch.dict("sys.modules", modules),
        ):
            path = Path(scratch) / "part.dwg"
            self.assertEqual(autocad.export_dwg(drawing, path, None, attach=True), path)
            self.assertEqual(path.read_bytes(), b"AC1032mock")
        self.assertEqual(model_space.AddBox.call_args.args[1:], (180, 16, 16))
        self.assertEqual(len(app.Documents.opened), 2)
        old.SaveAs.assert_not_called()
        old.Close.assert_not_called()
        new.SaveAs.assert_called_once_with(str(path))
        new.Close.assert_called_once_with(False)

    def test_new_drawing_refuses_ambiguous_document_collection(self):
        old = SimpleNamespace(HWND=124, Name="existing.dwg", ModelSpace=Mock())
        extra = SimpleNamespace(HWND=125, Name="new.dwg", ModelSpace=Mock())
        third = SimpleNamespace(HWND=126, Name="another.dwg", ModelSpace=Mock())
        documents = SimpleNamespace(
            Count=1, Item=lambda index: (old, extra, third)[index],
        )

        def add():
            documents.Count = 3
            return SimpleNamespace()

        documents.Add = Mock(side_effect=add)
        app = SimpleNamespace(Documents=documents, ActiveDocument=old)
        with patch.object(autocad, "monotonic", side_effect=[0, 3]):
            with self.assertRaisesRegex(DrawingError, "図面のモデル空間を確認できませんでした"):
                autocad._new_drawing(app, None, FakeComError)
        documents.Add.assert_called_once_with()

    def test_staging_refuses_to_replace_a_dwg_open_in_autocad(self):
        with TemporaryDirectory() as scratch:
            source = Path(scratch) / "original.dwg"
            output = Path(scratch) / "staged.dwg"
            opened = SimpleNamespace(FullName=str(source), Close=Mock())
            docs = SimpleNamespace(Count=1, Item=Mock(return_value=opened), Add=Mock())
            app = SimpleNamespace(Documents=docs)
            modules = {
                "pythoncom": SimpleNamespace(CoInitialize=Mock(), CoUninitialize=Mock()),
                "pywintypes": SimpleNamespace(com_error=FakeComError),
                "win32com.client": SimpleNamespace(VARIANT=FakeVariant),
                "win32com.client.dynamic": SimpleNamespace(Dispatch=Mock(return_value=app)),
            }
            data = {"schema_version": 3, "steps": [{"op": "call", "target": "app", "member": "ZoomExtents"}]}
            with patch.object(autocad.sys, "platform", "win32"), patch.dict("sys.modules", modules):
                with self.assertRaisesRegex(DrawingError, "この図面を閉じてください"):
                    autocad.export_dwg(data, output, "AutoCAD.Application.26", closed_source=source)
            docs.Add.assert_not_called()
            opened.Close.assert_not_called()
            self.assertFalse(output.exists())

    def test_export_saves_to_the_final_path_only_after_complete_execution(self):
        doc = SimpleNamespace(
            ModelSpace=SimpleNamespace(Count=1),
            SetVariable=lambda name, val: None,
            SaveAs=Mock(),
            Close=Mock(),
        )
        app = SimpleNamespace(Documents=SimpleNamespace(Add=lambda: doc), GetAcadState=idle_state)
        modules = {
            "pythoncom": SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None, VT_I2=2),
            "pywintypes": SimpleNamespace(com_error=FakeComError),
            "win32com.client": SimpleNamespace(VARIANT=FakeVariant),
            "win32com.client.dynamic": SimpleNamespace(Dispatch=lambda progid: app),
        }
        data = {"schema_version": 3, "steps": [{"op": "call", "target": "app", "member": "ZoomExtents"}]}
        with (
            TemporaryDirectory() as scratch,
            patch.object(autocad.sys, "platform", "win32"),
            patch.dict("sys.modules", modules),
        ):
            path = Path(scratch) / "part.dwg"
            progid = "AutoCAD.Application.26"
            with patch.object(autocad, "execute_document", side_effect=DrawingError("test failure")):
                with self.assertRaisesRegex(DrawingError, "test failure"):
                    autocad.export_dwg(data, path, progid)
            doc.SaveAs.assert_not_called()
            self.assertFalse(path.exists())

            def save_partial_then_fail(filename):
                Path(filename).write_bytes(b"partial")
                raise FakeComError("save failed")

            with patch.object(autocad, "execute_document") as execute:
                doc.SaveAs.side_effect = save_partial_then_fail
                with self.assertRaisesRegex(DrawingError, "save failed"):
                    autocad.export_dwg(data, path, progid)
                self.assertFalse(path.exists())

                doc.SaveAs.side_effect = lambda filename: Path(filename).write_bytes(b"invalid")
                with self.assertRaisesRegex(DrawingError, "DWGヘッダー"):
                    autocad.export_dwg(data, path, progid)
                self.assertFalse(path.exists())

                def save_final(filename):
                    self.assertEqual(filename, str(path))
                    with self.assertRaisesRegex(DrawingError, "保存が進行中"):
                        autocad.export_dwg(data, path, progid)
                    Path(filename).write_bytes(b"AC1032mock")

                doc.SaveAs.side_effect = save_final
                doc.Close.side_effect = AttributeError("Add.Close")
                self.assertEqual(autocad.export_dwg(data, path, progid), path)
                with self.assertRaisesRegex(DrawingError, "既にファイルがあります"):
                    autocad.export_dwg(data, path, progid)
                self.assertEqual(execute.call_count, 3)

            self.assertEqual(path.read_bytes(), b"AC1032mock")
            self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(doc.SaveAs.call_args_list, [call(str(path))] * 3)
        self.assertEqual(doc.Close.call_args_list, [call(False)] * 4)
