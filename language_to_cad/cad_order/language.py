"""注文文の語彙照合。寸法や形状の確定は後段で行う。"""

from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from importlib.resources import files
from itertools import groupby
import json
import re
import unicodedata


MAX_ORDER_LENGTH = 4000
NUMBER = re.compile(r"[+\-−]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
UNIT_ALIASES = {
    "ミリメートル": "mm", "ミリ": "mm", "mm": "mm",
    "センチメートル": "cm", "センチ": "cm", "cm": "cm",
    "メートル": "m", "m": "m", "マイクロメートル": "μm", "μm": "μm",
    "インチ": "in", "in": "in", "度": "deg", "deg": "deg", "°": "deg",
}
UNIT = re.compile(
    r"[ \t]*(" + "|".join(
        map(re.escape, sorted(UNIT_ALIASES, key=len, reverse=True))
    ) + r")(?=[x×][ \t]*[+\-−.0-9]|[^a-z]|$)"
)
DIMENSION_SEPARATOR = re.compile(r"[x×][ \t]*(?=[+\-−.0-9])")
PLAIN_TOKEN = re.compile(r"[a-z]+|[一-龯々]+|[ぁ-ゖ]+|[ァ-ヺー]+|.", re.DOTALL)


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


@dataclass(frozen=True)
class Term:
    id: str
    label: str
    group: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Candidate:
    term_id: str
    label: str
    alias: str
    similarity: float


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int
    kind: str
    term_id: str | None = None
    canonical: str | None = None
    number: str | None = None
    unit: str | None = None
    candidates: tuple[Candidate, ...] = ()


@dataclass(frozen=True)
class Analysis:
    normalized_text: str
    tokens: tuple[Token, ...]

    def as_dict(self) -> dict:
        return asdict(self)


class Lexicon:
    def __init__(self, terms: tuple[Term, ...]) -> None:
        self.terms = terms
        self._by_alias: dict[str, Term] = {}
        seen_ids: set[str] = set()
        for term in terms:
            if term.id in seen_ids:
                raise ValueError(f"語彙IDが重複しています: {term.id}")
            seen_ids.add(term.id)
            for entry in (term.label, *term.aliases):
                alias = normalize(entry).strip()
                if not alias:
                    raise ValueError(f"空の語彙が登録されています: {term.id}")
                previous = self._by_alias.setdefault(alias, term)
                if previous.id != term.id:
                    raise ValueError(f"語彙 {entry} は {previous.id} と {term.id} で重複しています")
        aliases = sorted(self._by_alias)
        self._by_initial = {
            initial: tuple(sorted(group, key=lambda alias: (-len(alias), alias)))
            for initial, group in groupby(aliases, key=lambda alias: alias[0])
        }

    @classmethod
    def load(cls) -> "Lexicon":
        rows = json.loads(files(__package__).joinpath("lexicon.json").read_text(encoding="utf-8"))
        return cls(tuple(Term(row["id"], row["label"], row["group"], tuple(row["aliases"])) for row in rows))

    def _exact(self, text: str, start: int, after_number: bool) -> tuple[str, Term] | None:
        for alias in self._by_initial.get(text[start], ()):
            if not text.startswith(alias, start):
                continue
            end = start + len(alias)
            if alias[0].isascii() and alias[0].isalpha() and start and _latin_word(text[start - 1]):
                continue
            if alias[-1].isascii() and alias[-1].isalpha() and end < len(text) and _latin_word(text[end]):
                continue
            term = self._by_alias[alias]
            if alias in {"つ", "個", "箇"} and not after_number:
                continue
            return alias, term
        return None

    def suggest(self, token: str) -> tuple[Candidate, ...]:
        token = normalize(token).strip()
        if not 3 <= len(token) <= 24 or not token.isalpha():
            return ()
        matches: dict[str, Candidate] = {}
        for alias, term in self._by_alias.items():
            if len(alias) < 3 or abs(len(alias) - len(token)) > 2:
                continue
            similarity = SequenceMatcher(None, token, alias, autojunk=False).ratio()
            if similarity < 0.74:
                continue
            candidate = Candidate(term.id, term.label, alias, round(similarity, 3))
            previous = matches.get(term.id)
            if previous is None or candidate.similarity > previous.similarity:
                matches[term.id] = candidate
        return tuple(sorted(matches.values(), key=lambda c: (-c.similarity, c.term_id))[:3])

    def analyze(self, order: str) -> Analysis:
        if not isinstance(order, str) or not order.strip():
            raise ValueError("注文文を入力してください。")
        text = normalize(order)
        if max(len(text), len(order)) > MAX_ORDER_LENGTH:
            raise ValueError(f"注文文は{MAX_ORDER_LENGTH}文字以下にしてください。")
        tokens = []
        start = 0
        while start < len(text):
            if text[start].isspace():
                start += 1
                continue
            after_number = bool(tokens and tokens[-1].kind == "quantity")
            exact = self._exact(text, start, after_number)
            if exact:
                alias, term = exact
                end = start + len(alias)
                tokens.append(Token(alias, start, end, "term", term.id, term.label))
            elif quantity := NUMBER.match(text, start):
                unit_match = UNIT.match(text, quantity.end())
                end = unit_match.end() if unit_match else quantity.end()
                unit = UNIT_ALIASES[unit_match[1]] if unit_match else None
                tokens.append(Token(text[start:end], start, end, "quantity", number=quantity[0].replace("−", "-"), unit=unit))
            elif after_number and DIMENSION_SEPARATOR.match(text, start):
                end = start + 1
                tokens.append(Token(text[start:end], start, end, "symbol", canonical="×"))
            else:
                end = PLAIN_TOKEN.match(text, start).end()
                for next_start in range(start + 1, end):
                    if self._exact(text, next_start, False):
                        end = next_start
                        break
                fragment = text[start:end]
                kind = "unmapped" if fragment.isalnum() else "symbol"
                tokens.append(Token(fragment, start, end, kind, candidates=self.suggest(fragment)))
            start = end
        return Analysis(text, tuple(tokens))


def _latin_word(char: str) -> bool:
    return char.isascii() and (char.isalpha() or char == "_")
