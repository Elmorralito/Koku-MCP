"""T0 attribution: a statement that reports what a named third party says (ADR-030).

"According to the Regional Reading Observatory, 64 % of members ask..." is not the document's
own assertion: the document repeats a claim whose origin is someone else. Stored as the
document's fact it takes the document's trust, and every document that repeats it looks like an
independent source. Here such a leaf is recognised by a cue word followed by a capitalised
name, in the languages of :data:`_CUES`, and the statement is attributed to that name with
certainty ``unverified``, so repeats from one origin share an asserter (ADR-008).

Only the leading attribution of a value counts (``According to X, ...``). A cue followed by
something that is not a capitalised name (``según lo acordado``) is not one. No model is used.

A table that says it was downloaded or exported but names no origin is the other half of the
same gap (:func:`unstated_origin`, ADR-035): the file claims a provenance it does not carry.

Sensitivity handling: values and names are user content; they are returned, never logged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from koku.mining.quotes import plain

#: Cue words, folded: Spanish, English, French, German, Italian, Portuguese, Catalan, Dutch.
_CUES = (
    "segun",
    "according to",
    "selon",
    "d'apres",
    "laut",
    "gemass",
    "secondo",
    "segundo",
    "de acordo com",
    "segons",
    "volgens",
)
#: Articles that may sit between the cue and the name, and words that join a name's parts.
_ARTICLES = frozenset(
    {"el", "la", "los", "las", "the", "le", "les", "l'", "der", "die", "das", "il", "lo", "gli"}
    | {"o", "a", "os", "as", "um", "uma", "els", "het"}
)
_JOINERS = frozenset(
    {"de", "del", "della", "di", "du", "des", "von", "van", "da", "do", "dos", "das", "of"}
    | {"y", "e", "and", "et", "und", "the", "la", "las", "los", "le", "el", "&", "i"}
)
#: Opening words of a line that says the file was fetched from somewhere, folded.
_EXPORT_CUES = (
    "descargad",
    "downloaded",
    "exportad",
    "exported",
    "exporte",
    "telecharge",
    "heruntergeladen",
    "exportiert",
    "scaricat",
    "esportat",
    "baixad",
    "descarregat",
    "gedownload",
    "geexporteerd",
)
_EXPORT_LINE = re.compile(r"^\W*(?:" + "|".join(_EXPORT_CUES) + r")")
_URL = re.compile(r"[a-z][a-z0-9+.-]*://|\bwww\.", re.IGNORECASE)
_MAX_PREFACE = 6
#: ``asserted_by`` key of a claim whose origin the file does not carry.
UNKNOWN_ORIGIN = "unknown"
_MAX_NAME = 80
_MAX_TOKENS = 8
_END = re.compile(r"[,:;]")
#: An elided article glued to the name: l'Institut, dell'Istituto.
_ELISION = re.compile(r"^(?:l|d|dell|all|nell|un)['\u2019]", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Attribution:
    """The origin a value credits: its name as written, and a stable key for ``asserted_by``."""

    name: str
    key: str


def attribution_of(value: str) -> Attribution | None:
    """The origin that ``value`` opens by crediting, or ``None``.

    A cue needs a capitalised name and then a comma, colon or semicolon, so ordinary prose is
    left alone.
    """
    text = value.strip()
    folded = plain(text)
    for cue in _CUES:
        if not folded.startswith(cue + " ") or len(folded) != len(text):
            continue
        rest = text[len(cue) + 1 :].lstrip()
        end = _END.search(rest)
        if end is None or end.start() > _MAX_NAME:
            return None
        name = _name(rest[: end.start()])
        return None if name is None else Attribution(name, _key(name))
    return None


def unstated_origin(preface: list[str]) -> bool:
    """True when the lines before a table say it was downloaded or exported and give no URL.

    ``preface`` is the text between the previous table (or the top) and this one. Headings
    and blank lines are ignored and only the last few lines count, so a note far above does
    not reach a table it was not written for. A URL, or an origin the line names with one, makes
    the origin stated. No language model is used.
    """
    lines = [line for line in preface if line.strip() and not line.lstrip().startswith("#")]
    for line in lines[-_MAX_PREFACE:]:
        if _EXPORT_LINE.match(plain(line)) and not _URL.search(line):
            return True
    return False


def _name(raw: str) -> str | None:
    tokens = _ELISION.sub("", raw.strip()).split()
    while tokens and tokens[0].casefold() in _ARTICLES:
        tokens = tokens[1:]
    if not tokens or len(tokens) > _MAX_TOKENS or not tokens[0][:1].isupper():
        return None
    for token in tokens[1:]:
        if not token[:1].isupper() and token.casefold() not in _JOINERS:
            return None
    if tokens[-1].casefold() in _JOINERS:
        return None
    return " ".join(tokens)


def _key(name: str) -> str:
    parts = [
        plain(token)
        for token in name.split()
        if token.casefold() not in _JOINERS and token.casefold() not in _ARTICLES
    ]
    return "-".join(re.sub(r"[^a-z0-9]+", "", part) for part in parts if part)
