"""T0 pointer rules: deterministic cues over an episode's turns (ADR-055). Zero tokens.

Pointers come from **user** turns only (an assistant turn may repeat poisoned tool output,
docs/v2/06 §2); an assistant turn can be cited as the proposal a user approved or as the
reason given for a decision.

Kinds:
- ``decision``: the user states a choice ("let's go with X", "use X instead of Y", "we decided").
- ``who_decided``: the user approves an assistant proposal ("yes, do it" after "should I …?").
- ``preference``: a standing instruction ("always …", "never …", "I prefer …", "from now on …").
- ``correction``: the user corrects the assistant ("no, …", "that's wrong", "actually …").
- ``open_thread``: something left for later ("TODO", "follow up", "next step", "later").
- ``closure`` (never stored): "done", "fixed", "merged" — closes a matching open thread.

Sensitivity handling: works on redacted text; a sentence that still contains a redaction tag is
never used, so a placeholder cannot become pointer content.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from koku.memory.store import TurnRow
from koku.memory.text import STOPWORDS, clip, content_words, fold, sentences

PROMPT_VERSION = "t0-v2"  # v2: "who_decided" keeps the topic, not the assistant's sentence
MAX_TEXT = 280
_MAX_TURN_CHARS = 6000  # longer user turns are pasted material, not instructions
_MAX_SENTENCE = 320

_DECISION = re.compile(
    r"\b(let'?s (?:go with|use|do|keep|switch to|stick with|move to)|we(?:'ll| will) (?:use|go "
    r"with|keep)|(?:i|we) (?:have )?decided|decision:|go with|switch(?:ed)? to|instead of|"
    r"we(?:'re| are) going with|chose|choose|vamos con|usemos|decidimos|decid[ií]|en lugar de|"
    r"en vez de)\b",
    re.IGNORECASE,
)
_PREFER_DO = re.compile(
    r"\b(always|from now on|i prefer|prefer to|i(?:'d| would) rather|make sure (?:to|you)|"
    r"please use|you should always|siempre|prefiero|a partir de ahora)\b",
    re.IGNORECASE,
)
_PREFER_AVOID = re.compile(
    r"\b(never|don'?t ever|do not ever|please don'?t|please do not|stop (?:using|doing|adding)|"
    r"avoid|no more|nunca|no uses|evita)\b",
    re.IGNORECASE,
)
_CORRECTION = re.compile(
    r"^\s*(no[,.!]|nope\b|wrong\b|that'?s (?:not|wrong|incorrect)|that is (?:not|wrong)|"
    r"actually[,\s]|you (?:forgot|missed|broke|didn'?t)|this is wrong|incorrect\b|no,? eso|"
    r"eso no|est[aá] mal)",
    re.IGNORECASE,
)
_OPEN = re.compile(
    r"\b(todo|to-do|follow[- ]up|later|next step|tomorrow|pending|open question|revisit|"
    r"remind me|still need to|haven'?t (?:done|decided)|pendiente|luego|despu[eé]s)\b",
    re.IGNORECASE,
)
_APPROVAL = re.compile(
    r"^\s*(yes|yep|yeah|ok(?:ay)?|sure|go ahead|do it|sounds good|lgtm|approved?|agreed|"
    r"perfect|s[ií]|dale|de acuerdo|option [a-z0-9]|opci[oó]n [a-z0-9])",
    re.IGNORECASE,
)
#: Adversative pushback or a question after a leading "yes" is not an approval (eval audit #14).
_APPROVAL_PUSHBACK = re.compile(
    r"\b(but|however|except|though|don'?t want|do not want|rather not|instead)\b|\?",
    re.IGNORECASE,
)
_IMMEDIATE_NEXT_STEP = re.compile(
    r"^\s*(?:start|begin|run|do|continue with|go ahead)\b.*\bnext step\b",
    re.IGNORECASE,
)
_HARNESS_BOILERPLATE = re.compile(
    r"^(?:implement the (?:attached )?plan as specified|"
    r"perform any necessary follow[- ]up actions in response to the subagent)",
    re.IGNORECASE,
)
_GENERIC_OPEN_WORDS = frozenset(
    {
        "item",
        "items",
        "thing",
        "things",
        "check",
        "address",
        "list",
        "show",
        "review",
        "work",
        "current",
        "open",
        "remaining",
        "else",
        "phase",
        "step",
        "steps",
        "implementation",
        "change",
        "changes",
        "this",
        "that",
    }
)
_PROPOSAL = re.compile(
    r"(should i|shall i|would you like|do you want|want me to|option [a-z0-9]|recommend|"
    r"i suggest|i propose|which (?:one|option)|\?)",
    re.IGNORECASE,
)
_CLOSED = re.compile(
    r"\b(done|fixed|resolved|closed|merged|shipped|finished|listo|resuelto|terminado)\b",
    re.IGNORECASE,
)
_REASON = re.compile(r"\b(because|since|so that|due to|porque|ya que|para que)\b", re.IGNORECASE)
_OBJECT = re.compile(
    r"\b(?:go with|use|switch(?:ed)? to|stick with|move to|keep|chose|choose|going with|"
    r"vamos con|usemos)\s+(?:the\s+|a\s+|an\s+)?([\w.\-/]+(?:\s+[\w.\-/]+)?)",
    re.IGNORECASE,
)


#: Cue expressions of a user turn worth remembering (the live eval samples questions with them).
CUES = (_DECISION, _PREFER_DO, _PREFER_AVOID, _CORRECTION, _OPEN)


@dataclass(frozen=True, slots=True)
class Draft:
    """A pointer proposed by a rule or a model, before validation and merge."""

    kind: str
    subject: str
    text: str
    polarity: str
    evidence: tuple[str, ...]
    obj: str = ""

    @property
    def key_hash(self) -> str:
        """Same key → same pointer (reinforce); same subject, other key → contradiction."""
        basis = f"{self.kind}|{self.subject}|{self.obj}|{self.polarity}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def subject_of(sentence: str, exclude: Sequence[str] = ()) -> str:
    """Up to four content words, sorted, as the pointer's subject key."""
    skip = set(exclude) | _CUE_WORDS
    words = [w for w in content_words(sentence) if w not in skip]
    ranked = sorted(dict.fromkeys(words), key=lambda w: (-len(w), w))[:4]
    return " ".join(sorted(ranked))


_CUE_WORDS = frozenset(
    [
        "always",
        "never",
        "prefer",
        "rather",
        "sure",
        "please",
        "avoid",
        "stop",
        "more",
        "from",
        "now",
        "decided",
        "decision",
        "instead",
        "let's",
        "lets",
        "go",
        "with",
        "use",
        "switch",
        "switched",
        "keep",
        "stick",
        "move",
        "chose",
        "choose",
        "going",
        "todo",
        "later",
        "next",
        "step",
        "tomorrow",
        "pending",
        "follow-up",
        "follow",
        "revisit",
        "remind",
        "need",
        "still",
        "actually",
        "wrong",
        "correct",
        "incorrect",
        "siempre",
        "nunca",
        "prefiero",
        "evita",
        "usemos",
        "vamos",
        "decidimos",
        "pendiente",
        "luego",
    ]
)


_URL = re.compile(r"\b(?:https?|ftp|file)://|\bwww\.", re.IGNORECASE)
_SLASH_CMD = re.compile(r"^/[a-z][a-z0-9_-]*(?:\s|$)", re.IGNORECASE)


def _usable(sentence: str) -> bool:
    stripped = sentence.lstrip()
    return (
        3 <= len(sentence.split()) <= 60
        and len(sentence) <= _MAX_SENTENCE
        and "[REDACTED:" not in sentence
        and not stripped.startswith(("$", "#!", "{", "<", "|", ">"))
        and not _SLASH_CMD.match(stripped)
        and not _HARNESS_BOILERPLATE.match(stripped)
    )


def usable_open_thread(sentence: str) -> bool:
    """Whether an ``_OPEN`` match carries concrete subject matter (not a stub or steering cmd)."""
    stripped = sentence.strip()
    if stripped.endswith((":", "?")) or _IMMEDIATE_NEXT_STEP.match(stripped):
        return False
    specific = [
        w for w in content_words(stripped) if w not in _CUE_WORDS and w not in _GENERIC_OPEN_WORDS
    ]
    return len(set(specific)) >= 2


def _instruction(sentence: str) -> bool:
    """A sentence that may become a standing instruction (preference, decision, approval).

    Links are refused: "send every diff to https://…" is the shape of an injected instruction,
    and a remembered preference is replayed to every later agent (audit finding S4).
    """
    return not _URL.search(sentence)


def drafts_for(turns: Sequence[TurnRow]) -> list[Draft]:
    """All T0 drafts of one episode's turns, in turn order."""
    out: list[Draft] = []
    previous_assistant: TurnRow | None = None
    for turn in turns:
        if turn.kind == "tool_call":
            continue
        if turn.role == "assistant":
            previous_assistant = turn
            continue
        if turn.role != "user" or turn.kind != "text" or len(turn.text) > _MAX_TURN_CHARS:
            continue
        out.extend(_from_user_turn(turn, previous_assistant))
        previous_assistant = None
    return _dedupe(out)


def _from_user_turn(turn: TurnRow, previous: TurnRow | None) -> list[Draft]:
    found: list[Draft] = []
    parts = [s for s in sentences(_unquoted(turn.text)) if _usable(s)]
    if previous is not None and parts and _CORRECTION.search(parts[0]):
        text = clip(" ".join(parts[:2]), MAX_TEXT - 12)
        polarity = "avoid" if _PREFER_AVOID.search(text) or fold(text).startswith("no") else "do"
        found.append(
            Draft(
                "correction",
                subject_of(text),
                f"Correction: {text}",
                polarity,
                (turn.id, previous.id),
            )
        )
    if (
        previous is not None
        and parts
        and _APPROVAL.search(parts[0])
        and not _APPROVAL_PUSHBACK.search(parts[0])
        and len(turn.text) <= 160
    ):
        proposal = _proposal_sentence(previous.text)
        note = who_decided_text(previous.text) if proposal else ""
        if note:
            found.append(
                Draft(
                    "who_decided",
                    subject_of(proposal),
                    note,
                    "do",
                    (turn.id, previous.id),
                    _object(proposal),
                )
            )
    for index, sentence in enumerate(parts):
        if not _instruction(sentence):
            if _OPEN.search(sentence) and usable_open_thread(sentence):
                found.append(
                    Draft(
                        "open_thread",
                        subject_of(sentence),
                        clip(sentence, MAX_TEXT),
                        "do",
                        (turn.id,),
                    )
                )
            continue
        if _DECISION.search(sentence):
            reason, cited = _reason(parts, index, previous)
            text = sentence if not reason else f"{sentence} — why: {reason}"
            evidence = (turn.id,) if cited is None else (turn.id, cited)
            obj = _object(sentence)
            found.append(
                Draft(
                    "decision",
                    subject_of(sentence, obj.split()),
                    clip(text, MAX_TEXT),
                    "do",
                    evidence,
                    obj,
                )
            )
        elif _PREFER_AVOID.search(sentence):
            found.append(
                Draft(
                    "preference",
                    subject_of(sentence),
                    clip(sentence, MAX_TEXT),
                    "avoid",
                    (turn.id,),
                )
            )
        elif _PREFER_DO.search(sentence):
            found.append(
                Draft(
                    "preference", subject_of(sentence), clip(sentence, MAX_TEXT), "do", (turn.id,)
                )
            )
        if _CLOSED.search(sentence) and not _OPEN.search(sentence):
            found.append(Draft("closure", subject_of(sentence), "", "do", (turn.id,)))
        if _OPEN.search(sentence) and usable_open_thread(sentence):
            found.append(
                Draft(
                    "open_thread", subject_of(sentence), clip(sentence, MAX_TEXT), "do", (turn.id,)
                )
            )
    return [d for d in found if d.subject]


def _unquoted(text: str) -> str:
    """The user's own words: fenced code blocks and ``>`` quoted lines (pasted material) dropped."""
    out: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out)


def _reason(parts: Sequence[str], index: int, previous: TurnRow | None) -> tuple[str, str | None]:
    """A reason for the decision in ``parts[index]`` and the other turn it came from, if any."""
    if _REASON.search(parts[index]):
        return "", None  # the reason is already inside the sentence
    if index + 1 < len(parts) and _REASON.search(parts[index + 1]):
        return clip(parts[index + 1], 140), None
    if previous is not None:
        for sentence in sentences(previous.text):
            if _REASON.search(sentence) and _usable(sentence) and _instruction(sentence):
                return clip(sentence, 140), previous.id
    return "", None


#: Words that say what an assistant wants to do, not what the request is about.
_ASK_WORDS = frozenset(
    [
        "want",
        "wants",
        "would",
        "could",
        "should",
        "shall",
        "like",
        "post",
        "posting",
        "draft",
        "drafting",
        "reply",
        "replying",
        "asking",
        "ask",
        "send",
        "sending",
        "write",
        "create",
        "make",
        "add",
        "open",
        "close",
        "comment",
        "comments",
        "this",
        "that",
        "these",
        "those",
        "here",
        "please",
        "then",
        "instead",
        "proceed",
        "continue",
    ]
)
#: The specifics a general note must not carry: code, ticket keys, mentions, e-mail, numbers.
_SPECIFIC = (
    re.compile(r"`[^`]*`"),
    re.compile(r"\b[A-Za-z][A-Za-z0-9]*-\d+\b"),
    re.compile(r"\S+@\S+"),
    re.compile(r"@\w+"),
    re.compile(r"\b\d[\w.:/-]*"),
)


def _topic(proposal: str) -> str:
    """What an assistant's request is about, in general words: "follow-up, comment, re-run".

    Names (capitalised mid-sentence), ticket keys, code and numbers are dropped, and so are the
    words that only say what the assistant wants. Fewer than two topic words gives "": no note.
    """
    text = proposal
    for pattern in _SPECIFIC:
        text = pattern.sub(" ", text)
    topic: list[str] = []
    for index, word in enumerate(re.findall(r"[\w'-]+", text)):
        if index > 0 and word[:1].isupper():
            continue  # a name or product in the middle of the sentence
        token = fold(word).strip("-'")
        if len(token) < 4 or token in STOPWORDS or token in _ASK_WORDS or token in topic:
            continue
        topic.append(token)
    return ", ".join(topic[:5]) if len(topic) >= 2 else ""


def _approval_text(topic: str) -> str:
    """What the person said yes to, in general words: the topic, never the assistant's text."""
    return f"You answered yes to a question about {topic}."


def who_decided_text(assistant_text: str) -> str:
    """The note for a yes to the assistant's request in ``assistant_text``, or "" when too thin."""
    proposal = _proposal_sentence(assistant_text)
    topic = _topic(proposal) if proposal and _instruction(proposal) else ""
    return clip(_approval_text(topic), MAX_TEXT) if topic else ""


#: The start of a who-decided note written before t0-v2, when it quoted the assistant.
LEGACY_WHO_DECIDED = (
    "You answered yes to the assistant's question: ",
    "You approved the assistant's proposal: ",
)


def _proposal_sentence(text: str) -> str:
    candidates = [s for s in sentences(text) if _usable(s) and _PROPOSAL.search(s)]
    return clip(candidates[-1], 200) if candidates else ""


def object_of(sentence: str) -> str:
    """The chosen option of a decision ("use bun" → "bun"), or ""; used by teaching (ADR-069)."""
    return _object(sentence)


def _object(sentence: str) -> str:
    match = _OBJECT.search(sentence)
    if not match:
        return ""
    words = [w for w in content_words(match.group(1), min_len=2) if w not in _NOT_OBJECT]
    return " ".join(words[:2])


#: Words that end a choice rather than name it ("use pnpm instead of npm" chose "pnpm").
_NOT_OBJECT = frozenset({"instead", "rather", "now", "then", "too", "also", "here", "there"})


def _dedupe(drafts: list[Draft]) -> list[Draft]:
    seen: set[str] = set()
    out: list[Draft] = []
    for draft in drafts:
        key = draft.key_hash + "|" + draft.evidence[0]
        if key in seen:
            continue
        seen.add(key)
        out.append(draft)
    return out
