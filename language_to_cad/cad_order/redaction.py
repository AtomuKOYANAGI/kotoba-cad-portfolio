"""Groqへ送る前に、注文文から顧客情報を除く。

1. 文単位の許可リスト: 設計条件の語を含む文だけを残す。宛名・署名・住所・納期などの文は丸ごと落とす。
2. 残した文の中の伏せ字: メール、URL、郵便番号、電話番号、会社名、敬称付きの人名、括弧書きを置き換える。

規則で拾えない名前（敬称のない人名や、種別のない会社名が条件と同じ文にある場合）は残るため、
送信前に利用者が確認する（__main__ の groq-beam）。効果の測定は experiments/customer_info_redaction を参照。
"""

import re

DESIGN_WORDS = re.compile(
    r"長さ|梁長|全長|片持|梁|荷重|材料|ヤング|ポアソン|密度|断面|幅|高さ|刻み|たわみ|撓み|応力|最軽量|"
    r"固定端|自由端|先端|SS400|GPa|MPa|kg/m|mm"
)
MASKS = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "［メール］"),
    (re.compile(r"https?://\S+"), "［URL］"),
    (re.compile(r"〒?\d{3}-\d{4}(?!\d)"), "［郵便番号］"),
    (re.compile(r"(?:TEL|電話|ＴＥＬ)?\s*0\d{1,4}-\d{1,4}-\d{3,4}"), "［電話］"),
    (re.compile(
        r"(?:株式会社|有限会社|合同会社)[^\s、。（）()]{1,20}"
        r"|[^\s、。（）()向]{1,20}?(?:株式会社|有限会社|合同会社|社|製作所|工業|工場)(?=[\s、。向のに（(]|$)"
    ), "［会社名］"),
    (re.compile(r"[^\s、。（）()]{1,10}(?:様|殿|さん)"), "［氏名］"),
    (re.compile(r"[（(][^）)]*[）)]"), ""),
)
SENTENCE = re.compile(r"[^。\n]+[。]?")


def redact_order(order: str) -> tuple[str, list[str]]:
    """送る文と、除いた文・語の一覧を返す。"""
    kept, removed = [], []
    for match in SENTENCE.finditer(order):
        sentence = match.group().strip()
        line_end = order[match.end():match.end() + 1] == "\n"
        if not sentence:
            continue
        if not DESIGN_WORDS.search(sentence):
            removed.append(sentence)
            continue
        for pattern, label in MASKS:
            removed.extend(pattern.findall(sentence))
            sentence = pattern.sub(label, sentence)
        kept.append(sentence + ("\n" if line_end else ""))
    return "".join(kept).strip(), removed
