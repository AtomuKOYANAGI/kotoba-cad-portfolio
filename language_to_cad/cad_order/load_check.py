"""注文全体に書かれた荷重と、抽出した荷重1件を照合する。

計算モデルが扱えるのは「全長の等分布荷重」か「自由端の集中荷重」のどちらか1件だけ。
LLMが荷重の一部を落としても、抽出結果と引用だけを見ていると気付けないため、注文の全文を調べる。
数値の個数では判定しない。同じ荷重の言い直し（100 N と 0.1 kN、0.5 N/mm × 200 mm）は1件として扱う。

語と単位の規則で探すので、規則にない言い回しの荷重は見つけられない。
"""

from decimal import Decimal
import re
import unicodedata

from .units import unit_symbols


KIND_LABELS = {"uniform_full_span": "全長の等分布荷重", "tip_point": "自由端の集中荷重"}

_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_FORCE = re.compile(
    rf"(?<![A-Za-z0-9.,])(?P<value>{_NUMBER})\s*(?P<unit>k?N\s*/\s*mm|k?N\s*/\s*m|kgf|tf|k?N)"
    r"(?![A-Za-z0-9])(?!\s*/\s*[A-Za-z])(?!\s*[·・⋅*]\s*m)", re.I,
)
_NEWTONS = {"n": Decimal(1), "kn": Decimal(1000)}
_NEWTONS_PER_MM = {"n/mm": Decimal(1), "kn/mm": Decimal(1000), "n/m": Decimal("0.001"), "kn/m": Decimal(1)}
_FORCE_RANGE = re.compile(rf"{_NUMBER}\s*(?:k?N)?\s*(?:[~〜–-]|から)\s*{_NUMBER}\s*k?N(?![A-Za-z0-9/])", re.I)

_SPECIAL = r"自重|軸力|軸方向(?:の)?(?:荷重|力)|(?:引張|圧縮|ねじり|衝撃|繰り?返し|風|雪|地震|熱|温度|面)荷重|動荷重|振動荷重"
_LOAD_WORD = rf"(?:等分布荷重|分布荷重|集中荷重|点荷重|先端荷重|荷重|モーメント|{_SPECIAL})"
# 「集中荷重はありません」「自重は無視」など、荷重が無いという記述は調べる前に除く。
_NEGATED = re.compile(
    rf"{_LOAD_WORD}(?!以外)[^。、\n\d]{{0,12}}?"
    r"(?:ありません|(?<!し)(?<!れ)(?<!か)ない(?!と)|なし|無し|かかりません|かからない|作用しません|作用しない|受けません|"
    r"無視(?!でき|しない|せず)|考慮しない(?!と|わけ)|考慮しません|考慮不要|不要|ではなく)"
)
_UNIFORM = re.compile(
    r"等分布|分布荷重|(?:均等|均一|一様)[^。、\n先自断]{0,12}(?:荷重|力が|かか|作用|分布)|荷重[^。、\n]{0,15}(?:均等|均一|一様)"
    r"|\bUDL\b|(?:uniform(?:ly)?[ -]+)?distributed load|uniformly distributed", re.I,
)
_POINT = re.compile(
    rf"集中荷重|点荷重|先端荷重|(?:自由端|先端|先っぽ)(?:に|へ|で)[^。、\n]{{0,20}}?(?:荷重|力[がを]|おもり|重り|錘|{_NUMBER}\s*k?N(?![A-Za-z/]))"
    r"|(?:point|concentrated|tip) load", re.I,
)
_UNSUPPORTED = re.compile(
    rf"{_SPECIAL}|(?:三角形?|台形)(?:状)?(?:の)?(?:分布|荷重)|水圧|self[- ]?weight"
    r"|(?:モーメント|トルク|偶力)[^。、\n]{0,8}(?:荷重|作用|かか|かけ|加わ|加え|受け)"
    rf"|{_NUMBER}\s*k?N\s*[·・⋅*]?\s*m{{1,2}}(?![A-Za-z0-9])", re.I,
)
_HANGING_MASS = re.compile(
    rf"{_NUMBER}\s*(?:kg|キログラム|キロ)(?!\s*/|f|[A-Za-z0-9])[^。、\n]{{0,15}}?(?:おもり|重り|錘|吊|載|積|搭載)"
    rf"|(?:おもり|重り|錘|荷物)[^。、\n]{{0,10}}{_NUMBER}\s*(?:kg|キログラム|キロ)(?!\s*/)", re.I,
)
_SEVERAL = re.compile(
    rf"{_NUMBER}\s*k?N\s*ずつ|(?:[2-9]|二|三|四|複数)\s*(?:か|箇|ヶ|カ|ケ|個)所[^。、\n]{{0,20}}荷重", re.I)
_NUMBERED_LOAD = re.compile(r"荷重(?:ケース|条件)?\s*([1-9])(?!\d|\.\d|\s*k?[NG])", re.I)
_ADDITION = re.compile(
    rf"(?:さらに|更に|加えて|別に|別途|ほかに|他に|もう一つ|もうひとつ|追加で|追加の|同時に)[^。\n]{{0,40}}?(?:荷重|{_NUMBER}\s*k?N)", re.I)
_PARTIAL = re.compile(
    rf"(?:半分|一部分?|区間|(?<!断面の)(?<!断面)(?<!幅の)中央|中間|途中)[^。、\n]{{0,20}}?(?:荷重|力が|{_NUMBER}\s*k?N(?![A-Za-z/]))", re.I)
_FROM_ROOT = re.compile(
    rf"(?:壁|固定端|根元)から\s*(?P<value>{_NUMBER})\s*(?P<unit>mm|cm|m)[^。、\n]{{0,12}}?(?:位置|地点|ところ|所)"
    rf"[^。、\n]{{0,20}}?(?:荷重|力が|{_NUMBER}\s*k?N(?![A-Za-z/]))", re.I)
_MILLIMETERS = {"mm": Decimal(1), "cm": Decimal(10), "m": Decimal(1000)}


def _decimal(value) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def load_issues(order: str, draft: dict) -> list[str]:
    """抽出結果 draft に含まれない荷重や、計算モデルが扱えない荷重を、確認事項の文で返す。"""
    text = unicodedata.normalize("NFKC", order)
    text = re.sub(r"(?<=\d)\s*newtons?\b", " N", unit_symbols(text), flags=re.I)
    text = _NEGATED.sub("", text)
    load = draft.get("load", {})
    length, total = _decimal(draft.get("length_mm")), _decimal(load.get("total_force_n"))
    amounts = [
        (re.sub(r"\s+", " ", match.group()), Decimal(match["value"].replace(",", "")),
         re.sub(r"\s", "", match["unit"]).casefold())
        for match in _FORCE.finditer(text)
    ]

    def is_extracted(value: Decimal, unit: str) -> bool:
        if unit in _NEWTONS:
            return value * _NEWTONS[unit] == total
        if unit in _NEWTONS_PER_MM:
            return length is not None and value * _NEWTONS_PER_MM[unit] * length == total
        return False

    issues = []
    kinds = [kind for kind, pattern in (("uniform_full_span", _UNIFORM), ("tip_point", _POINT)) if pattern.search(text)]
    if (len(kinds) > 1 or _SEVERAL.search(text) or len(set(_NUMBERED_LOAD.findall(text))) > 1
            or (len(amounts) > 1 and _ADDITION.search(text))):
        found = "、".join(dict.fromkeys([KIND_LABELS[kind] for kind in kinds] + [label for label, *_ in amounts]))
        issues.append(f"注文に複数の荷重があります（{found}）。この計算は荷重1件だけに対応しているため、"
                      "同時に作用するのか、どの荷重で設計するのかを確認してください。")
    elif kinds and load.get("kind") in KIND_LABELS and load["kind"] != kinds[0]:
        issues.append(f"注文の荷重は{KIND_LABELS[kinds[0]]}と読めますが、抽出結果は{KIND_LABELS[load['kind']]}です。荷重の種類を確認してください。")
    if total is not None:
        missing = list(dict.fromkeys(label for label, value, unit in amounts if not is_extracted(value, unit)))
        if missing:
            issues.append(f"注文にある {'、'.join(missing)} が、抽出した load（合計 {load['total_force_n']} N）と対応しません。"
                          "見落とした荷重がないか確認してください。")
    if _FORCE_RANGE.search(text):
        issues.append("荷重の大きさが範囲で書かれています。設計に使う荷重の値を確認してください。")
    special = [match.group() for pattern in (_UNSUPPORTED, _HANGING_MASS) for match in pattern.finditer(text)]
    if special:
        issues.append(f"この計算で扱えない荷重の記述があります（{'、'.join(dict.fromkeys(special))}）。荷重条件を確認してください。")
    elsewhere = [match for match in _FROM_ROOT.finditer(text)
                 if Decimal(match["value"].replace(",", "")) * _MILLIMETERS[match["unit"].casefold()] != length]
    if _PARTIAL.search(text) or elsewhere:
        issues.append("荷重の作用位置が、全長または自由端ではない可能性があります。荷重の位置と範囲を確認してください。")
    return issues
