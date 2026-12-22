"""Groqへ送る前に、注文文から顧客情報を除く。

1. 設計条件の語も数量も含まない文は丸ごと落とす。宛名・署名・住所・納期などの文がこれにあたる。
2. 残した文では、メール、URL、郵便番号、電話番号、住所、番号、会社名、敬称や「担当：」の付いた人名だけを伏せる。
3. 括弧書きは「、」で区切った項目ごとに調べ、設計条件を含む項目は残す。
4. 伏せた後の文を元の注文と比べ、消えた設計条件の語や数量を返す。

規則で拾えない名前（敬称のない人名や、種別のない会社名が条件と同じ文にある場合）は残るため、
送信前に利用者が確認する（__main__ の groq-beam）。効果の測定は experiments/customer_info_redaction と
experiments/safety_regression を参照。
"""

from collections import Counter
import re


_QUANTITY = r"\d[\d,.]*\s*(?:kg|g/cm|[GMk]?Pa|k?N|mm|cm|m|ミリ|センチ|メートル|キログラム|k?ニュートン|ギガパスカル|メガパスカル)(?![A-Za-z])"
_WORDS = (
    r"両端支持|両端固定|単純支持|固定端|自由端|先端|両端|片持ち?|一端|他端|片側|両側|反対側|根元|支持|支え|固定|自由|連続梁|"
    r"等分布|集中荷重|分布|荷重|自重|モーメント|トルク|おもり|均等|均一|一様(?!子)|全長|全体|全域|中央|"
    r"長さ|梁長|梁|断面|中実|中空|矩形|長方形|円形|円管|幅|高さ|肉厚|板厚|厚さ|刻み|ピッチ|"
    r"材料|ヤング|縦弾性|ポアソン|密度|単位体積質量|たわみ|撓み|応力|安全率|安全係数|最軽量|軽く|軽い|"
    r"柱|支点|載せ|載る|吊|干渉|禁止領域|取付空間|取り付け空間|在庫長|SS\d{3}|"
    r"cantilever|beam|cross-section|load|modulus|density|deflection|stress|UDL"
)
DESIGN = re.compile(rf"{_WORDS}|{_QUANTITY}", re.I)

_NAME = "一-龥々〆ァ-ヶーA-Za-zＡ-Ｚａ-ｚ"
_PARTICLE = "はがをにへでとものや"
_COMPANY_END = r"(?=[\s、。・：:｜|向宛のはがをにへでとも様御（()）]|から|より|$)"
_ADJECTIVE = re.compile(r"一様$")
PLAIN_MASKS = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "［メール］"),
    (re.compile(r"https?://[^\s、。（）]+"), "［URL］"),
    (re.compile(r"(?:TEL|電話|ＴＥＬ)?\s*[:：]?\s*(?<!\d)0\d{1,4}-\d{1,4}-\d{3,4}(?!\d)"), "［電話］"),
    (re.compile(r"〒\s*\d{3}-\d{4}(?!\d)|(?<![\d-])\d{3}-\d{4}(?![\d-]|\s*(?:mm|cm|m|k?N|[GMk]?Pa|kg|ミリ))"), "［郵便番号］"),
    (re.compile(r"(?:東京都|北海道|京都府|大阪府|[一-龥]{2,3}県)[^\s、。（）]{1,30}?\d+(?:[-−]\d+)*(?:号|番地?)?"), "［住所］"),
    (re.compile(r"(?:案件|図面?|注文|見積|管理|型)番号?\s*[：:]?\s*[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"), "［番号］"),
    (re.compile(r"(?:担当者?|責任者|氏名|発注者|顧客名?|客先)\s*[：:]\s*[^\s、。（）]+"), "［担当］"),
)
# 会社名・人名は、日本語では前の語と続けて書かれるため、設計条件の語まで巻き込んだ場合はその分を残す。
NAME_MASKS = (
    (re.compile(
        r"(?:株式会社|有限会社|合同会社)[^\s、。（）()]{1,20}?"
        rf"(?=(?:[{_PARTICLE}]|から|より|向け)(?![ぁ-ん])|[\s、。（）()様]|向け|には|では|$)"
        rf"|[^\s、。（）()「」：:｜|]{{1,20}}?(?:株式会社|有限会社|合同会社|社|製作所|工業|工場){_COMPANY_END}"
    ), "［会社名］"),
    (re.compile(
        rf"(?:[{_NAME}]{{1,4}}[ 　])?[{_NAME}]{{1,12}}(?:(?<![同仕多模異])様(?![々式子相態])|殿(?![堂])|(?<![摂華])氏(?![名])|さん)"
        r"|(?<![ぁ-ん])(?!たくさん)[ぁ-ん]{1,6}(?:様(?![々式子相態])|さん)"
    ), "［氏名］"),
)
_ABBREVIATED_COMPANY = re.compile(r"[（(]株[）)]|㈱")
_PARENTHESIS = re.compile(r"[（(]([^（）()]*)[）)]")
_SENTENCE = re.compile(r"[^。\n]+。?|\n")


def _is_uniform_word(before: str, after: str) -> bool:
    """「一様」が敬称（例：山田健一様）ではなく、荷重や断面の形容かどうか。"""
    run = re.search(rf"[{_NAME}]*$", before).group()
    return not run or re.match(r"な|分布|荷重|断面", after) is not None or bool(re.search(rf"(?:{_WORDS}|方向|径)$", run))


def _mask_names(text: str, pattern: re.Pattern, label: str, removed: list[str]) -> str:
    def replace(match: re.Match) -> str:
        found = match.group()
        if _ADJECTIVE.search(found) and _is_uniform_word(text[:match.end() - 2], text[match.end():]):
            return found
        # 「片持ち梁の発注元はテスト重工株式会社」のように、設計条件の語の後に助詞や空白があれば、そこまでは残す。
        keep = 0
        for design in DESIGN.finditer(found):
            boundary = re.match(rf"[{_PARTICLE}\s　]+", found[design.end():])
            if boundary:
                keep = design.end() + boundary.end()
        removed.append(found[keep:])
        return found[:keep] + label
    return pattern.sub(replace, text)


def _mask(text: str, removed: list[str]) -> str:
    for pattern, label in PLAIN_MASKS:
        removed.extend(match.group() for match in pattern.finditer(text))
        text = pattern.sub(label, text)
    for pattern, label in NAME_MASKS:
        text = _mask_names(text, pattern, label, removed)
    return text


def _redact_parentheses(sentence: str, removed: list[str]) -> str:
    def replace(match: re.Match) -> str:
        parts = re.split(r"([、，,])", match.group(1))
        items, separators = parts[::2], ["", *parts[1::2]]
        kept = []
        for separator, item in zip(separators, items):
            if DESIGN.search(item):
                kept.append((separator if kept else "") + item)
            elif item.strip():
                removed.append(item.strip())
        return match.group()[0] + "".join(kept) + match.group()[-1] if kept else ""
    return _PARENTHESIS.sub(replace, sentence)


def _design_tokens(text: str) -> Counter:
    tokens = Counter()
    for match in DESIGN.finditer(text):
        word = match.group()
        if word == "一様" and not _is_uniform_word(text[:match.start()], text[match.end():]):
            continue
        tokens[re.sub(r"\s", "", word)] += 1
    return tokens


def redact_order(order: str) -> tuple[str, list[str], list[str]]:
    """送る文、除いた文・語、伏せ字で消えた設計条件の語・数量を返す。"""
    kept, removed = [], []
    source = _ABBREVIATED_COMPANY.sub("株式会社", order)
    for match in _SENTENCE.finditer(source):
        sentence = match.group()
        if sentence == "\n":
            if kept and kept[-1] != "\n":
                kept.append(sentence)
        elif DESIGN.search(sentence):
            kept.append(_mask(_redact_parentheses(sentence.strip(), removed), removed))
        elif sentence.strip():
            removed.append(sentence.strip())
    sent = "".join(kept).strip()
    lost = _design_tokens(order) - _design_tokens(sent)
    return sent, removed, sorted(lost.elements())
