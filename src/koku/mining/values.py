"""Extension 1, values: what a number or date in a quote means, and the key two statements share.

A statement that says "420 thousand euros a year" and another that says "EUR 420,000 / year"
state the same value. Core mode compares text and calls them different; with values the engine
reads each one into a structure (:class:`Value`), builds a key from what it is about, and compares
the structures (docs/v1/03 §4 group 1, §9).

Numbers follow the locale of the asset: es, pt, de, fr and it write ``1.234,56``; en writes
``1,234.56``. Babel supplies the decimal separator of a locale when it is installed; the language
list below covers the rest. Dates are read with ``dateparser`` when it is installed, and by the
patterns below (ISO, day-month-year, month names in es and en) when not. The two optional
libraries only widen what is understood; nothing here needs them.

Sensitivity handling: quotes are user content, read in memory. Nothing is logged; results are
numbers and short codes.
"""

from __future__ import annotations

import importlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date

from koku.model.hashing import sha256_hex

#: Languages whose decimal separator is a comma. Babel refines this for any other locale.
_COMMA_DECIMAL = frozenset(
    {"es", "pt", "de", "fr", "it", "nl", "ca", "ro", "ru", "pl", "cs", "tr", "id", "da", "sv", "nb"}
)
_CURRENCY = {
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "us$": "USD",
    "r$": "BRL",
    "$": "USD",
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "dolar": "USD",
    "dolares": "USD",
    "£": "GBP",
    "gbp": "GBP",
    "cop": "COP",
    "peso": "COP",
    "pesos": "COP",
    "mxn": "MXN",
    "brl": "BRL",
}
_SCALES = (
    ("mil millones", 1_000_000_000),
    ("billion", 1_000_000_000),
    ("millones", 1_000_000),
    ("millon", 1_000_000),
    ("million", 1_000_000),
    ("thousand", 1_000),
    ("mil", 1_000),
    ("bn", 1_000_000_000),
    ("k", 1_000),
)
_PERIODS = (
    (
        ("per month", "a month", "monthly", "al mes", "mensual", "/month", "/mes", "por mes"),
        "month",
    ),
    (
        ("per year", "a year", "annual", "yearly", "al ano", "anual", "/year", "/ano", "por ano"),
        "year",
    ),
    (("per week", "a week", "weekly", "a la semana", "semanal", "/week", "por semana"), "week"),
    (("per day", "a day", "daily", "al dia", "diario", "/day", "por dia"), "day"),
    (("per hour", "an hour", "hourly", "la hora", "por hora", "/hour", "/hora", "/h"), "hour"),
)
_OPERATORS = (
    ("at least", ">="),
    ("no less than", ">="),
    ("minimo", ">="),
    ("al menos", ">="),
    ("at most", "<="),
    ("no more than", "<="),
    ("maximo", "<="),
    ("como maximo", "<="),
    ("more than", ">"),
    ("over", ">"),
    ("mas de", ">"),
    ("less than", "<"),
    ("under", "<"),
    ("menos de", "<"),
    ("about", "~"),
    ("approximately", "~"),
    ("aproximadamente", "~"),
    ("around", "~"),
    ("cerca de", "~"),
)
_MONTHS = {
    **{
        name: number
        for number, name in enumerate(
            (
                "january",
                "february",
                "march",
                "april",
                "may",
                "june",
                "july",
                "august",
                "september",
                "october",
                "november",
                "december",
            ),
            1,
        )
    },
    **{
        name: number
        for number, name in enumerate(
            (
                "enero",
                "febrero",
                "marzo",
                "abril",
                "mayo",
                "junio",
                "julio",
                "agosto",
                "septiembre",
                "octubre",
                "noviembre",
                "diciembre",
            ),
            1,
        )
    },
    **{
        name: number
        for number, name in enumerate(
            ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
        )
    },
    **{
        name: number
        for number, name in enumerate(
            ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"), 1
        )
    },
}
_NUMBER = re.compile(r"\d[\d.,\u00a0\u202f' ]*\d|\d")
_RANGE = re.compile(r"(?<=\d)\s*(?:-|\u2013|\u2014|to|a|hasta)\s*(?=[^\d\s]*\d)", re.IGNORECASE)
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
_NAMED_DMY = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+(?:de\s+)?([a-zñ]+)\.?[\s,-]+(?:de\s+)?(\d{4})\b"
)
_NAMED_MDY = re.compile(r"\b([a-zñ]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")


@dataclass(frozen=True, slots=True)
class Value:
    """What a quote says in numbers. ``low`` and ``high`` are scaled: 420 thousand is 420000."""

    form: str
    low: float | None = None
    high: float | None = None
    operator: str = "="
    unit: str | None = None
    currency: str | None = None
    scale: int = 1
    period: str | None = None
    tolerance: float = 0.0
    locale: str = ""
    day: str | None = None

    def as_dict(self) -> dict[str, object]:
        """The stored form, without empty fields."""
        return {key: item for key, item in asdict(self).items() if item not in (None, "", 1, 0.0)}

    def __repr__(self) -> str:
        return f"Value(form={self.form!r})"


def fold(text: str) -> str:
    """Lower case without accents, for matching words."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def uses_decimal_comma(locale: str) -> bool | None:
    """Whether ``locale`` writes the decimal separator as a comma, or ``None`` when unknown.

    Babel decides when it is installed and knows the locale; else the language does.
    """
    if not locale:
        return None
    try:
        babel = importlib.import_module("babel")
        symbols = babel.Locale.parse(locale.replace("-", "_")).number_symbols["latn"]
        return bool(str(symbols["decimal"]) == ",")
    except Exception:  # noqa: S110 - optional; an unknown locale is not an error
        pass
    language = locale.replace("_", "-").split("-")[0].casefold()
    if language in _COMMA_DECIMAL:
        return True
    return False if language == "en" else None


def parse_number(text: str, locale: str = "") -> float | None:
    """The number ``text`` holds, read by ``locale``'s separators, or ``None``.

    ``1.234,56`` and ``1,234.56`` are one thousand two hundred thirty-four and fifty-six
    hundredths in their own locales. When both separators appear, the last one is the decimal.
    When only one appears and it could be either (``1.234``), the locale decides; with no locale
    a lone separator followed by exactly three digits is a thousands separator.
    """
    cleaned = re.sub(r"[\s\u00a0\u202f']", "", text.strip())
    if not cleaned or not re.fullmatch(r"[+-]?\d[\d.,]*", cleaned):
        return None
    sign = -1.0 if cleaned.startswith("-") else 1.0
    cleaned = cleaned.lstrip("+-")
    comma, dot = cleaned.rfind(","), cleaned.rfind(".")
    if comma >= 0 and dot >= 0:
        decimal = "," if comma > dot else "."
    elif comma >= 0 or dot >= 0:
        separator = "," if comma >= 0 else "."
        parts = cleaned.split(separator)
        if len(parts) > 2:
            decimal = ""
        elif len(parts[-1]) != 3:
            decimal = separator
        else:
            comma_decimal = uses_decimal_comma(locale)
            if comma_decimal is None:
                decimal = ""
            else:
                decimal = "," if comma_decimal else "."
                decimal = decimal if decimal == separator else ""
    else:
        decimal = ""
    if decimal:
        whole, _, fraction = cleaned.rpartition(decimal)
        digits = re.sub(r"[.,]", "", whole) + "." + fraction
    else:
        digits = re.sub(r"[.,]", "", cleaned)
    try:
        return sign * float(digits)
    except ValueError:
        return None


def parse_value(text: str, locale: str = "") -> Value | None:
    """Read the first number, range or date of ``text`` into a :class:`Value`, or ``None``.

    A date is tried first so ``2026-10-13`` is not read as a subtraction. A number keeps the
    words around it that change its meaning: an operator ("at least"), a currency, a scale
    ("420 thousand"), a percent sign and a period ("a month").
    """
    when = parse_date(text, locale)
    if when is not None:
        return Value(form="date", day=when.isoformat(), locale=locale)
    folded = fold(text)
    match = _NUMBER.search(text)
    if match is None:
        return None
    first = parse_number(match.group(0), locale)
    if first is None:
        return None
    end = match.end()
    second: float | None = None
    ranged = _RANGE.match(text, end)
    if ranged is not None:
        tail = _NUMBER.match(text[ranged.end() :].lstrip("$€£ "))
        if tail is not None:
            second = parse_number(tail.group(0), locale)
            end = len(text) - len(text[ranged.end() :].lstrip("$€£ ")) + tail.end()
    scale = _scale_of(fold(text[end : end + 24]).strip())
    low, high = first * scale, (second * scale if second is not None else None)
    percent = "%" in text or " percent" in folded or "por ciento" in folded
    window = fold(text[max(0, match.start() - 6) : match.end() + 14])
    currency = next((code for token, code in _CURRENCY.items() if _has_token(window, token)), None)
    return Value(
        form="percent" if percent else ("money" if currency else "scalar"),
        low=low,
        high=high if high is not None else (low if second is None else None),
        operator=_operator_of(fold(text[: match.start()])),
        currency=currency,
        scale=scale,
        period=_period_of(folded),
        locale=locale,
    )


def values_equal(first: Value, second: Value, tolerance: float = 0.0) -> bool:
    """Same form, same bounds within a relative ``tolerance``, and the same period and currency."""
    if first.form != second.form or first.currency != second.currency:
        return False
    if first.period != second.period:
        return False
    if first.form == "date":
        return first.day == second.day
    return _close(first.low, second.low, tolerance) and _close(first.high, second.high, tolerance)


def values_agree(first: str, second: str, locale: str = "") -> bool | None:
    """Whether two quotes state the same value: ``True``, ``False``, or ``None`` if unreadable."""
    left, right = parse_value(first, locale), parse_value(second, locale)
    if left is None or right is None:
        return None
    return values_equal(left, right)


def fold_key(text: str) -> str:
    """One part of a key as :func:`key_of` stores it: folded and whitespace-collapsed."""
    return _clean(text)


def key_of(
    subject: str, metric: str | None = None, scenario: str | None = None, period: str | None = None
) -> tuple[dict[str, str], str]:
    """The key two statements about one thing share, and its hash.

    Each part is folded (accents and case) and whitespace-collapsed, so "Costo por hora" and
    "costo  por hora" meet. A statement with no subject has no key.
    """
    parts = {
        "subject": _clean(subject),
        "metric": _clean(metric or ""),
        "scenario": _clean(scenario or ""),
        "period": _clean(period or ""),
    }
    present = {name: text for name, text in parts.items() if text}
    if "subject" not in present:
        return {}, ""
    return present, sha256_hex(json.dumps(present, sort_keys=True, ensure_ascii=False))


def parse_date(text: str, locale: str = "") -> date | None:
    """The first calendar date in ``text``: ISO, day-month-year, or a month named in es or en.

    A numeric ``13/10/2026`` is day first unless the locale is en-US, where it is month first.
    ``dateparser`` is tried afterwards when it is installed.
    """
    folded = fold(text)
    found = _ISO.search(folded)
    if found is not None:
        return _make(int(found.group(1)), int(found.group(2)), int(found.group(3)))
    found = _DMY.search(folded)
    if found is not None:
        first, second, year = int(found.group(1)), int(found.group(2)), int(found.group(3))
        if first > 12:
            month_first = False
        elif second > 12:
            month_first = True
        else:
            month_first = locale.replace("_", "-").casefold() in {"en-us", "en"}
        return _make(year, first, second) if month_first else _make(year, second, first)
    found = _NAMED_DMY.search(folded)
    if found is not None and found.group(2) in _MONTHS:
        return _make(int(found.group(3)), _MONTHS[found.group(2)], int(found.group(1)))
    found = _NAMED_MDY.search(folded)
    if found is not None and found.group(1) in _MONTHS:
        return _make(int(found.group(3)), _MONTHS[found.group(1)], int(found.group(2)))
    return _with_dateparser(text, locale)


def _with_dateparser(text: str, locale: str) -> date | None:
    if not re.search(r"[a-zA-Z]{3,}", text) or not re.search(r"\d", text):
        return None
    try:
        dateparser = importlib.import_module("dateparser")
        languages = [locale.replace("_", "-").split("-")[0]] if locale else None
        parsed = dateparser.parse(text, languages=languages)
    except Exception:
        return None
    return parsed.date() if parsed is not None else None


def _make(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _scale_of(after: str) -> int:
    for word, factor in _SCALES:
        if after == word or after.startswith(word + " ") or after.startswith(word + "."):
            return factor
        if len(word) <= 2 and after.startswith(word) and not after[len(word) :][:1].isalpha():
            return factor
    return 1


def _has_token(window: str, token: str) -> bool:
    if not token[0].isalnum() or not token[-1].isalnum():
        return token in window
    return re.search(rf"(?<![a-z]){re.escape(token)}(?![a-z])", window) is not None


def _operator_of(before: str) -> str:
    """The comparison in the words just before the number ("at least", "menos de"), else ``=``."""
    tail = before[-32:]
    for phrase, symbol in _OPERATORS:
        if re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", tail):
            return symbol
    return "="


def _period_of(folded: str) -> str | None:
    folded = re.sub(r"\s*/\s*", "/", folded)
    for phrases, name in _PERIODS:
        if any(phrase in folded for phrase in phrases):
            return name
    return None


def _close(left: float | None, right: float | None, tolerance: float) -> bool:
    if left is None or right is None:
        return left is right
    scale = max(abs(left), abs(right), 1e-12)
    return abs(left - right) <= max(tolerance, 1e-9) * scale


def _clean(text: str) -> str:
    return " ".join(fold(text).split())


def as_mapping(value: Value | None) -> Mapping[str, object] | None:
    """``value`` in the form that is stored, or ``None``."""
    return None if value is None else value.as_dict()
