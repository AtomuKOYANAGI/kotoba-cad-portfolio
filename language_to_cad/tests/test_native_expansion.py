import json
import math
from pathlib import Path
import unittest

from cad_order.activex_program import ActiveXProgram
from cad_order.drawing import DrawingError
from cad_order.program import catalog, compile_program, compile_script


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class Entity:
    def __init__(self, space, name):
        self.space = space
        self.name = name
        self.Volume = 200
        self.Area = 42

    def __getattr__(self, name):
        def call(*args):
            self.space.log.append((name, args))
            if name == "Delete":
                self.space.entities.remove(self)
            elif name == "Boolean":
                self.Volume += -20 if args[0] == 2 else 20
                args[1].Delete()
            elif name in {"Mirror", "Mirror3D", "SectionSolid", "CheckInterference"}:
                return self.space.create(name)
            elif name in {"ArrayRectangular", "ArrayPolar", "Offset", "Explode"}:
                count = {"Offset": 1, "Explode": 3}.get(name)
                if count is None:
                    count = (args[0] if name == "ArrayPolar" else math.prod(args[:3])) - 1
                return tuple(self.space.create(name) for _ in range(count))
            elif name == "SliceSolid":
                self.Volume /= 2
                if args[-1]:
                    return self.space.create(name, volume=self.Volume)
        return call


class Space:
    def __init__(self, log):
        self.entities = []
        self.log = log

    @property
    def Count(self):
        return len(self.entities)

    def create(self, name, volume=200):
        entity = Entity(self, name)
        entity.Volume = volume
        self.entities.append(entity)
        return entity

    def __getattr__(self, name):
        def call(*args):
            self.log.append((name, args))
            result = self.create(name)
            return (result,) if name == "AddRegion" else result
        return call


class Blocks:
    def __init__(self, log):
        self.log = log
        self.definitions = {}

    def Add(self, base, name):
        self.log.append(("Blocks.Add", (base, name)))
        space = Space(self.log)
        self.definitions[name] = space
        return space


class Layers:
    def __init__(self):
        self.created = {}

    def Item(self, name):
        if name not in self.created:
            raise RuntimeError()
        return self.created[name]

    def Add(self, name):
        layer = type("Layer", (), {})()
        self.created[name] = layer
        return layer


class Doc:
    def __init__(self):
        self.log = []
        self.ModelSpace = Space(self.log)
        self.Blocks = Blocks(self.log)
        self.Layers = Layers()


def sample(name):
    return json.loads((EXAMPLES / (name + ".json")).read_text())


def execute(data):
    doc = Doc()
    runner = ActiveXProgram(doc, tuple, tuple, lambda: None, RuntimeError)
    count = runner.execute(compile_program(data))
    return doc, count


class NativeExpansionTests(unittest.TestCase):
    def test_api_count_deduplicates_methods_and_links(self):
        meta = catalog()
        apis = {item.partition(" (")[0] for op in meta["operations"] for item in op["activex"].split(", ")}
        self.assertEqual(set(meta["api_methods"]), apis)
        self.assertEqual(meta["api_method_count"], len(apis))
        self.assertEqual(set(meta["api_references"]), apis)
        self.assertTrue(all(url.startswith("https://help.autodesk.com/") for url in meta["api_references"].values()))

    def test_all_registered_methods_are_exercised_by_sample_programs(self):
        called = set()
        for name in ("native_annotations", "native_solids", "native_assembly", "robot_arm", "l_bracket", "dimensioned_plate"):
            doc, _ = execute(sample(name))
            called.update(method for method, _ in doc.log)
        if "Boolean" in called:
            called.add("3DSolid.Boolean")
        self.assertEqual(set(catalog()["api_methods"]) - called, set())

    def test_hatch_outer_before_every_other_hatch_call(self):
        doc, count = execute(sample("native_annotations"))
        methods = [method for method, _ in doc.log]
        created_at = methods.index("AddHatch")
        self.assertEqual(methods[created_at + 1:created_at + 4], ["AppendOuterLoop", "AppendInnerLoop", "Evaluate"])
        self.assertEqual(count, 26)
        call = next(args for name, args in doc.log if name == "AddLeader")
        self.assertEqual(call[-1], 2)
        table = next(args for name, args in doc.log if name == "AddTable")
        self.assertEqual(table, ((142.0, 82.0, 0.0), 4, 2, 8.0, 34.0))

    def test_mesh_arrays_and_transient_solids_are_handled(self):
        doc, count = execute(sample("native_solids"))
        self.assertEqual(count, 18)
        self.assertEqual(doc.ModelSpace.Count, 18)
        mesh = next(args for name, args in doc.log if name == "AddPolyfaceMesh")
        self.assertEqual(len(mesh[0]), 12)
        self.assertEqual(mesh[1][:4], (1, 3, 2, 0))

    def test_array_counts_and_local_block_members(self):
        doc, count = execute(sample("native_assembly"))
        self.assertEqual(count, 18)
        self.assertEqual(len(doc.Blocks.definitions), 1)
        definition = next(iter(doc.Blocks.definitions.values()))
        self.assertEqual(definition.Count, 2)
        self.assertEqual([item.name for item in definition.entities], ["AddLightWeightPolyline", "AddText"])
        args = next(args for name, args in doc.log if name == "ArrayRectangular")
        self.assertEqual(args, (2, 3, 1, 23.0, 26.0, 0.0))

    def test_existing_robot_still_renders_31_independent_entities(self):
        doc, count = execute(sample("robot_arm"))
        self.assertEqual(count, 31)
        self.assertEqual(doc.ModelSpace.Count, 31)

    def test_hatch_rejects_intersecting_holes_before_calling_autocad(self):
        data = sample("native_annotations")
        hatch = next(row for row in data["operations"] if row["op"] == "hatch")
        hatch["holes"].append([[15, 20], [30, 20], [30, 35], [15, 35]])
        with self.assertRaisesRegex(DrawingError, "交差または接触"):
            compile_program(data)

    def test_multi_entity_output_cannot_be_used_as_single_tool(self):
        data = sample("native_assembly")
        data["operations"].append({"id": "invalid", "op": "scale", "source": "roller_grid", "base": [0, 0, 0], "factor": 1.5})
        with self.assertRaisesRegex(DrawingError, "複数図形"):
            compile_program(data)

    def test_transformed_solid_can_participate_in_boolean(self):
        data = compile_script("""
        直方体 {"名前":"box","中心":[0,0,0],"サイズ":[10,10,10]}
        円柱 {"名前":"drill","中心":[0,0,0],"半径":3,"高さ":20}
        等倍尺度変更 {"名前":"large","元図形":"box","基点":[0,0,0],"倍率":1.2}
        穴加工 {"名前":"part","母材":"large","工具":["drill"]}
        出力 part
        """)
        doc, count = execute(data)
        self.assertEqual(count, 1)
        self.assertIn("ScaleEntity", [method for method, _ in doc.log])

    def test_polyface_data_rejects_out_of_range_indices(self):
        data = sample("native_solids")
        face = next(row for row in data["operations"] if row["op"] == "polyface")
        face["faces"][0][0] = 10
        with self.assertRaisesRegex(DrawingError, "頂点番号"):
            compile_program(data)
