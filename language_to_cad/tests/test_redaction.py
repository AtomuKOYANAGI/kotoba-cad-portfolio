from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_order.__main__ import main
from cad_order.redaction import redact_order

from tests.test_groq_beam import ORDER, catalog_replies, complete_plan, response

DEMO = ORDER.strip()
CUSTOMER_ORDER = (
    "サンプル精機株式会社 設計部 山田太郎様\n案件番号：SK-2026-0412\n"
    "テスト重工株式会社向けに、" + DEMO.replace("材料はSS400で、", "材料はSS400で（ダミー化学の搬送装置XR-500）、")
    + "\n架空工業株式会社 佐藤花子\nTEL 03-1234-5678\nhanako.sato@example.com\n"
    "納入先：〒100-0001 東京都千代田区架空町1-2-3\n"
)
CUSTOMER_INFO = ["サンプル精機", "山田太郎", "SK-2026-0412", "テスト重工", "ダミー化学", "XR-500",
                 "架空工業", "佐藤花子", "03-1234-5678", "hanako.sato@example.com", "100-0001", "架空町"]


class RedactOrderTest(unittest.TestCase):
    def test_order_without_customer_information_is_unchanged(self):
        self.assertEqual(redact_order(ORDER), (DEMO, [], []))

    def test_customer_information_is_removed_and_design_numbers_are_kept(self):
        sent, removed, lost = redact_order(CUSTOMER_ORDER)
        for item in CUSTOMER_INFO:
            self.assertNotIn(item, sent)
        self.assertTrue(removed)
        self.assertEqual(lost, [])
        for number in ("200", "100", "205", "0.30", "7850", "5〜50", "1 mm", "0.20", "43"):
            self.assertIn(number, sent)
        self.assertIn("［会社名］向けに、長さ200 mm", sent)

    def test_name_without_honorific_in_a_design_sentence_is_left_for_the_person(self):
        sent, _, _ = redact_order("高橋が担当する、" + DEMO)
        self.assertIn("高橋", sent)

    def test_line_breaks_between_kept_lines_are_preserved(self):
        sent, removed, lost = redact_order("梁の長さ200 mm\n荷重は合計100 N\nよろしくお願いします\n")
        self.assertEqual(sent, "梁の長さ200 mm\n荷重は合計100 N")
        self.assertEqual(removed, ["よろしくお願いします"])

    def test_design_conditions_survive(self):
        orders = (
            "片持ち梁（長さ200 mm、中実矩形断面）の断面寸法を決めてください。許容たわみ（先端）は0.20 mm、許容曲げ応力（固定端）は43 MPaとします。",
            "・荷重：全長に等分布、合計100 N（横荷重）\n・材料：SS400（ヤング率205 GPa、ポアソン比0.30、密度7850 kg/m³）",
            "荷重はUDL（全長等分布）で合計 W = 100 N。",
            "幅の範囲｜5〜50 mm（1 mm刻み）\n高さの範囲｜5〜50 mm（1 mm刻み）",
            "全長に一様な荷重をかける。",
            "全長一様分布の荷重とします。",
            "荷重は全長に一様。",
            "長さ200 mmの梁（両端支持）。",
            "仕様：長さ200 mm、同様の断面で多様な幅を検討。",
            "梁の長さは100-2000 mmの範囲です。",
            "反対側の端は自由です。",
            "右側は柱に載せます。",
        )
        for order in orders:
            with self.subTest(order=order):
                self.assertEqual(redact_order(order), (order, [], []))

    def test_customer_information_next_to_conditions_is_masked_and_conditions_stay(self):
        cases = (
            ("長さ200 mmの梁（テスト重工株式会社向け、両端支持）。", ["テスト重工"], ["200 mm", "両端支持"]),
            ("材料はSS400（ダミー化学の搬送装置XR-500、ヤング率205 GPa）です。", ["ダミー化学", "XR-500"], ["SS400", "ヤング率205 GPa"]),
            ("山田健一様の梁は全長に一様な荷重100 Nを受けます。", ["山田", "健一"], ["全長に一様な荷重100 N"]),
            ("片持ち梁の発注元はテスト重工株式会社で、長さ200 mmです。", ["テスト重工"], ["片持ち梁", "長さ200 mm"]),
            ("株式会社テストの長さ200 mmの片持ち梁です。", ["テスト"], ["長さ200 mmの片持ち梁"]),
            ("佐藤 花子様、先端に50 Nの荷重をかけてください（連絡先 03-1234-5678）。", ["佐藤", "花子", "1234"], ["先端に50 Nの荷重"]),
            ("（株）アルファ向けの梁、長さ200 mm", ["アルファ"], ["梁、長さ200 mm"]),
            ("担当：鈴木、梁の長さ200 mm", ["鈴木"], ["梁の長さ200 mm"]),
        )
        for order, private, design in cases:
            with self.subTest(order=order):
                sent, removed, lost = redact_order(order)
                for item in private:
                    self.assertNotIn(item, sent)
                for item in design:
                    self.assertIn(item, sent)
                self.assertTrue(removed)
                self.assertEqual(lost, [])

    def test_conditions_that_cannot_be_kept_are_reported(self):
        sent, _, lost = redact_order("先端技研株式会社向けの梁で、長さ200 mmです。")
        self.assertNotIn("技研", sent)
        self.assertEqual(lost, ["先端"])


@patch.dict("os.environ", {"GROQ_API_KEY": "test-key"})
class ConfirmBeforeSendTest(unittest.TestCase):
    LOSSY_ORDER = "先端技研株式会社向けの治具です。" + DEMO

    def run_cli(self, answer, *extra, replies=(), order=CUSTOMER_ORDER):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "order.txt"
            path.write_text(order, encoding="utf-8")
            args = ["cad_order", "groq-beam", str(path), *extra]
            with (
                patch("cad_order.groq.urlopen", side_effect=list(replies)) as send,
                patch("sys.argv", args),
                patch("sys.stdin", StringIO(answer)),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()) as shown,
            ):
                code = main()
        return code, send, output.getvalue(), shown.getvalue()

    def test_declining_sends_nothing(self):
        for answer in ("n\n", "\n", ""):
            with self.subTest(answer=answer):
                code, send, _, shown = self.run_cli(answer)
                self.assertNotEqual(code, 0)
                send.assert_not_called()
                self.assertIn("Groqへ送る文", shown)
                self.assertIn("山田太郎様", shown)  # 除いたものとして利用者に見せる
                self.assertIn("送信を取り消しました", shown)

    def test_accepting_sends_only_the_redacted_order(self):
        plan = complete_plan()
        code, send, output, _ = self.run_cli("y\n", replies=[*catalog_replies(), response(plan)])
        self.assertEqual(send.call_count, 3)
        packets = [call.args[0].data.decode("utf-8") for call in send.call_args_list]
        for item in CUSTOMER_INFO:
            for packet in packets:
                self.assertNotIn(json.dumps(item, ensure_ascii=False)[1:-1], packet)
        self.assertEqual(json.loads(output)["redaction"], {
            "applied": True, "removed_count": len(redact_order(CUSTOMER_ORDER)[1]), "lost_conditions": [],
            "human_confirmation": "accepted",
        })

    def test_yes_skips_the_prompt_but_still_redacts(self):
        code, send, output, shown = self.run_cli("", "--yes", replies=[*catalog_replies(), response(complete_plan())])
        self.assertEqual(send.call_count, 3)
        self.assertNotIn("山田太郎", send.call_args_list[0].args[0].data.decode("utf-8"))
        self.assertIn("確認を省略", shown)
        self.assertEqual(json.loads(output)["redaction"]["human_confirmation"], "skipped_by_yes_option")

    def test_no_redact_sends_the_full_order(self):
        code, send, _, _ = self.run_cli("y\n", "--no-redact", replies=[*catalog_replies(), response(complete_plan())])
        self.assertIn("山田太郎", send.call_args_list[0].args[0].data.decode("utf-8"))

    def test_shown_text_is_exactly_the_text_sent(self):
        for flags in ((), ("--no-redact",)):
            with self.subTest(flags=flags):
                _, send, _, shown = self.run_cli("y\n", *flags, replies=[*catalog_replies(), response(complete_plan())])
                displayed = shown.split("=== Groqへ送る文 ===\n", 1)[1].split("\n=== 送る文はここまで ===", 1)[0]
                for call in send.call_args_list:
                    self.assertEqual(json.loads(call.args[0].data)["messages"][1]["content"], displayed)

    def test_lost_condition_is_explained_and_never_sent_without_a_person(self):
        code, send, _, shown = self.run_cli("", "--yes", order=self.LOSSY_ORDER)
        self.assertEqual(code, 2)
        send.assert_not_called()
        self.assertIn("設計条件が伏せ字で消えました", shown)
        self.assertIn("先端", shown)
        code, send, _, _ = self.run_cli("n\n", order=self.LOSSY_ORDER)
        send.assert_not_called()
        _, send, _, _ = self.run_cli("y\n", order=self.LOSSY_ORDER, replies=[*catalog_replies(), response(complete_plan())])
        self.assertEqual(send.call_count, 3)
        self.assertNotIn("技研", json.loads(send.call_args_list[0].args[0].data)["messages"][1]["content"])

    def test_failure_while_redacting_does_not_send_the_original(self):
        with patch("cad_order.__main__.redact_order", side_effect=ValueError("伏せ字に失敗しました。")):
            code, send, _, _ = self.run_cli("y\n", "--yes")
        self.assertEqual(code, 2)
        send.assert_not_called()

    def test_support_condition_removed_by_redaction_is_checked_in_the_original(self):
        order = DEMO.replace("片持ち梁", "梁") + "両端支持です。"
        with patch("cad_order.__main__.redact_order", return_value=(DEMO, ["両端支持です。"], [])):
            code, _, output, _ = self.run_cli("", "--yes", order=order,
                                              replies=[*catalog_replies(), response(complete_plan())])
        self.assertEqual(code, 4)
        self.assertTrue(any("支持条件" in text for text in json.loads(output)["questions"]))


if __name__ == "__main__":
    unittest.main()
