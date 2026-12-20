"""Groqへ送る前に、注文文から設計条件の文だけを残し、顧客情報を伏せる。

方式は2段階。
1. 文単位の許可リスト: 設計条件の語を含む文だけを残す。宛名・署名・住所などの文は丸ごと落ちる。
2. 残した文の中の伏せ字: 会社名、敬称付きの人名、メール、URL、電話番号、郵便番号、括弧書きを置き換える。

敬称のない人名や、条件と同じ文に書かれた固有名詞は規則で拾えないことがある。その漏れは
run_redaction.py の leak 判定で数える。
"""

import re

DESIGN_WORDS = re.compile(
    r"長さ|梁長|全長|片持|梁|荷重|材料|ヤング|ポアソン|密度|断面|幅|高さ|刻み|たわみ|撓み|応力|最軽量|"
    r"固定端|自由端|先端|SS400|GPa|MPa|kg/m|mm"
)
MASKS = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "［メール］"),
    (re.compile(r"https?://\S+"), "［URL］"),
    (re.compile(r"〒?\d{3}-\d{4}(?!\d)"), "［郵便番号］"),
    (re.compile(r"(?:TEL|電話|ＴＥＬ)?\s*0\d{1,4}-\d{1,4}-\d{3,4}"), "［電話］"),
    (re.compile(r"(?:株式会社|有限会社|合同会社)[^\s、。（）()]{1,20}|[^\s、。（）()向]{1,20}?(?:株式会社|有限会社|合同会社|社|製作所|工業|工場)(?=[\s、。向のに（(]|$)"), "［会社名］"),
    (re.compile(r"[^\s、。（）()]{1,10}(?:様|殿|さん)"), "［氏名］"),
    (re.compile(r"[（(][^）)]*[）)]"), ""),
]
SENTENCE = re.compile(r"[^。\n]+[。]?")


def redact(order: str) -> tuple[str, list[str]]:
    """送信用の文と、落とした文・伏せた語の一覧を返す。"""
    text = order
    kept, removed = [], []
    for sentence in SENTENCE.findall(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if not DESIGN_WORDS.search(sentence):
            removed.append(sentence)
            continue
        for pattern, label in MASKS:
            for hit in pattern.findall(sentence):
                removed.append(hit)
            sentence = pattern.sub(label, sentence)
        kept.append(sentence)
    return "".join(kept), removed


if __name__ == "__main__":
    import sys
    sent, dropped = redact(sys.stdin.read())
    print(sent)
    print("--- 除いたもの", *dropped, sep="\n")
