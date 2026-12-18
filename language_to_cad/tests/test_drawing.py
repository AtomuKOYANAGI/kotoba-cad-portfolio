import json
import unittest
from unittest.mock import MagicMock, call

from cad_order.autocad import _create_entities
from cad_order.drawing import Circle, DrawingError, Polyline, build_entities, compile_order, decode_drawing
from cad_order.language import Lexicon


EXAMPLE = (
    "原点を左下に、120mm×80mmのプレート。四隅にΦ6mmの通し穴。"
    "各辺から穴中心までの距離は10mm。"
)


class DrawingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lexicon = Lexicon.load()

    def compile(self, text):
        return compile_order(self.lexicon.analyze(text))

    def test_plate_geometry_and_json_roundtrip(self):
        drawing = self.compile(EXAMPLE)
        parsed = decode_drawing(json.dumps(drawing))
        self.assertEqual(drawing, parsed)
        self.assertEqual(build_entities(parsed), (
            Polyline(((0, 0), (120, 0), (120, 80), (0, 80))),
            Circle((10, 10), 3), Circle((110, 10), 3),
            Circle((110, 70), 3), Circle((10, 70), 3),
        ))

    def test_centimeter_diameter_to_millimeter_radius(self):
        result = self.compile("原点を中央に、φ２センチメートルの円形を描いてください。")
        self.assertEqual(build_entities(result), (Circle((0, 0), 10),))

    def test_rectangle_uses_width_and_height(self):
        result = self.compile("原点を左下に、横幅12cm、高さ8cmの矩形を描いて。")
        self.assertEqual(build_entities(result), (Polyline(((0, 0), (120, 0), (120, 80), (0, 80))),))

    def test_rejects_missing_units_origin_and_unsupported_feature(self):
        for text in (
            "原点を中心に、直径20の円を描いて。",
            "中心に、直径20mmの円を描いて。",
            EXAMPLE.replace("通し穴", "止まり穴"),
            EXAMPLE.replace("各辺から穴中心までの距離", "端からの距離"),
            EXAMPLE + "板厚は5mm。",
        ):
            with self.subTest(text=text), self.assertRaises(DrawingError):
                self.compile(text)

    def test_rejects_intersecting_or_tangent_holes(self):
        for inset in (2, 3, 37, 38, 55):
            with self.subTest(inset=inset), self.assertRaises(DrawingError):
                self.compile(EXAMPLE.replace("10mm。", f"{inset}mm。"))

    def test_rejects_non_numeric_and_out_of_range_parameters(self):
        for invalid in (-1, True, "10", float("inf"), float("nan"), 10 ** 1000):
            with self.subTest(invalid=str(invalid)[:20]), self.assertRaises(DrawingError):
                drawing = self.compile(EXAMPLE)
                drawing["parameters"]["diameter"] = invalid
                build_entities(drawing)

    def test_rejects_duplicate_keys_and_unknown_templates(self):
        with self.assertRaises(DrawingError):
            decode_drawing('{"schema_version":1,"schema_version":2}')
        drawing = self.compile(EXAMPLE)
        drawing["template"] = "unknown"
        with self.assertRaises(DrawingError):
            build_entities(drawing)

    def test_activex_method_names_array_dimensions_and_polyline_closure(self):
        model_space = MagicMock()
        _create_entities(model_space, build_entities(self.compile(EXAMPLE)), tuple)
        model_space.AddLightWeightPolyline.assert_called_once_with((0, 0, 120, 0, 120, 80, 0, 80))
        self.assertIs(model_space.AddLightWeightPolyline.return_value.Closed, True)
        self.assertEqual(model_space.AddLightWeightPolyline.return_value.Elevation, 0)
        self.assertEqual(model_space.AddCircle.call_args_list, [
            call((10, 10, 0), 3), call((110, 10, 0), 3),
            call((110, 70, 0), 3), call((10, 70, 0), 3),
        ])
