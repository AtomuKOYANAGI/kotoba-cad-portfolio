import unittest

from cad_order.language import Lexicon, Term


class LanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lexicon = Lexicon.load()

    def test_prefers_longer_mechanical_terms(self):
        analysis = self.lexicon.analyze("４隅に座グリと非貫通穴。ピッチ円直径は５０ミリ。")
        self.assertEqual(
            [token.term_id for token in analysis.tokens if token.kind == "term"],
            ["four_corners", "counterbore", "blind_hole", "bolt_circle"],
        )

    def test_fullwidth_dimensions_and_units(self):
        analysis = self.lexicon.analyze("１２０ｍｍＸ８０ＭＭの矩形板、Φ６ミリの穴")
        self.assertEqual(
            [(token.number, token.unit) for token in analysis.tokens if token.kind == "quantity"],
            [("120", "mm"), ("80", "mm"), ("6", "mm")],
        )
        self.assertEqual([token.text for token in analysis.tokens if token.canonical == "×"], ["x"])

    def test_keeps_exact_value_and_unit(self):
        analysis = self.lexicon.analyze("座標（−１．２ｃｍ、＋０．３μｍ）に０．２インチの穴")
        self.assertEqual(
            [(token.number, token.unit) for token in analysis.tokens if token.kind == "quantity"],
            [("-1.2", "cm"), ("+0.3", "μm"), ("0.2", "in")],
        )
        for token in analysis.tokens:
            self.assertEqual(analysis.normalized_text[token.start:token.end], token.text)

    def test_typo_is_a_suggestion(self):
        token = self.lexicon.analyze("プレエト").tokens[0]
        self.assertEqual(token.kind, "unmapped")
        self.assertIsNone(token.term_id)
        self.assertEqual(token.candidates[0].term_id, "plate")

    def test_does_not_match_circle_inside_an_english_word(self):
        analysis = self.lexicon.analyze("semicircle circle")
        self.assertEqual([token.term_id for token in analysis.tokens], [None, "circle"])

    def test_count_suffix_requires_a_number(self):
        analysis = self.lexicon.analyze("３つ角を加工する。穴をつける。")
        self.assertEqual([token.term_id for token in analysis.tokens if token.kind == "term"], ["count", "hole"])

    def test_rejects_conflicting_normalized_alias(self):
        with self.assertRaises(ValueError):
            Lexicon((Term("a", "Ａ", "shape", ()), Term("b", "a", "position", ())))

    def test_rejects_blank_and_oversized_orders(self):
        for order in (" 　", "長" * 4001):
            with self.subTest(order_length=len(order)), self.assertRaises(ValueError):
                self.lexicon.analyze(order)
