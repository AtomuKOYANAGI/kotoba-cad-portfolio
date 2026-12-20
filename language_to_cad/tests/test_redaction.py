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
        self.assertEqual(redact_order(ORDER), (DEMO, []))

    def test_customer_information_is_removed_and_design_numbers_are_kept(self):
        sent, removed = redact_order(CUSTOMER_ORDER)
        for item in CUSTOMER_INFO:
            self.assertNotIn(item, sent)
        self.assertTrue(removed)
        for number in ("200", "100", "205", "0.30", "7850", "5〜50", "1 mm", "0.20", "43"):
            self.assertIn(number, sent)
        self.assertIn("［会社名］向けに、長さ200 mm", sent)

    def test_name_without_honorific_in_a_design_sentence_is_left_for_the_person(self):
        sent, _ = redact_order("高橋が担当する、" + DEMO)
        self.assertIn("高橋", sent)

    def test_line_breaks_between_kept_lines_are_preserved(self):
        sent, removed = redact_order("梁の長さ200 mm\n荷重は合計100 N\nよろしくお願いします\n")
        self.assertEqual(sent, "梁の長さ200 mm\n荷重は合計100 N")
        self.assertEqual(removed, ["よろしくお願いします"])


@patch.dict("os.environ", {"GROQ_API_KEY": "test-key"})
class ConfirmBeforeSendTest(unittest.TestCase):
    def run_cli(self, answer, *extra, replies=()):
        with TemporaryDirectory() as folder:
            order = Path(folder) / "order.txt"
            order.write_text(CUSTOMER_ORDER, encoding="utf-8")
            args = ["cad_order", "groq-beam", str(order), *extra]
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
        self.assertEqual(json.loads(output)["redaction"], {"applied": True, "removed_count": len(redact_order(CUSTOMER_ORDER)[1])})

    def test_yes_skips_the_prompt_but_still_redacts(self):
        code, send, _, shown = self.run_cli("", "--yes", replies=[*catalog_replies(), response(complete_plan())])
        self.assertEqual(send.call_count, 3)
        self.assertNotIn("山田太郎", send.call_args_list[0].args[0].data.decode("utf-8"))
        self.assertIn("確認を省略", shown)

    def test_no_redact_sends_the_full_order(self):
        code, send, _, _ = self.run_cli("y\n", "--no-redact", replies=[*catalog_replies(), response(complete_plan())])
        self.assertIn("山田太郎", send.call_args_list[0].args[0].data.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
