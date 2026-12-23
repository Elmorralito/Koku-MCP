"""T0 test-name rules: JS titles are read as before, and hostile input cannot stall the regex."""

from __future__ import annotations

import time

import pytest

from koku.mining.testnames import _names


@pytest.mark.parametrize(
    ("source", "titles"),
    [
        ('it("must reject an empty token", () => {})', ["must reject an empty token"]),
        ("test('never logs the query', () => {})", ["never logs the query"]),
        (r"it('should keep don\'t as one word', () => {})", ["should keep don't as one word"]),
        ('it("must keep a \\"quoted\\" word", () => {})', ['must keep a \\"quoted\\" word']),
        ('it("renders a button", () => {})', []),  # no norm stated: an index entry only
        ('it("must never close', []),  # unterminated title
        ('it("must span\nlines", () => {})', []),  # a title stays on one line
    ],
)
def test_js_titles_must_be_read_as_before(source: str, titles: list[str]) -> None:
    assert [rendered for _line, rendered, _quote in _names(source, "a.spec.ts")] == titles


def test_a_long_run_of_backslashes_must_not_stall_the_title_pattern() -> None:
    # CodeQL py/redos: `\\.` and `.` both matched a backslash, so an unterminated title with many
    # escape pairs backtracked exponentially.
    hostile = 'it("' + "\\a" * 5000
    started = time.perf_counter()
    assert _names(hostile, "a.spec.ts") == []
    assert time.perf_counter() - started < 1.0
