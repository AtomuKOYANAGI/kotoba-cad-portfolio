"""注文文の単位表記を記号にそろえる。"""

import re


# 片仮名・漢字の単位を記号に置き換えてから数値と単位を読む。密度の「1立方メートルあたり7850キログラム」も扱う。
_PER_VOLUME = (
    (re.compile(r"(?:1\s*)?立方メートル(?:あたり|当たり|につき)\s*(?:は|が)?\s*(\d[\d,.]*)\s*(?:キログラム|kg)"), r"\1 kg/m3"),
    (re.compile(r"(?:1\s*)?立方センチ(?:メートル)?(?:あたり|当たり|につき)\s*(?:は|が)?\s*(\d[\d,.]*)\s*(?:グラム|g)"), r"\1 g/cm3"),
)
_UNIT_WORDS = (
    ("ギガパスカル", "GPa"), ("メガパスカル", "MPa"), ("キロニュートン", "kN"), ("ニュートン", "N"),
    ("ミリメートル", "mm"), ("センチメートル", "cm"), ("ミリ", "mm"), ("センチ", "cm"), ("メートル", "m"),
)


def unit_symbols(text: str) -> str:
    for pattern, replacement in _PER_VOLUME:
        text = pattern.sub(replacement, text)
    for word, symbol in _UNIT_WORDS:
        text = re.sub(rf"(?<=\d)\s*{word}", symbol, text)
    return text
