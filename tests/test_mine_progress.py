"""The bar ``koku mine`` draws while a pass runs."""

from io import StringIO

from koku.cli.progress import MineBar


def test_the_bar_names_the_counts_and_not_a_path() -> None:
    out = StringIO()
    bar = MineBar(out, disable=False, mininterval=0)
    bar.update({"done": 1, "total": 4, "mined": 1, "unchanged": 0, "failed": 0})
    bar.close()
    text = out.getvalue().replace("\r", "\n")
    assert "mining" in text
    assert "1/4" in text
    assert "mined 1" in text
    assert "unchanged 0" in text
    assert "failed 0" in text
    assert "policy" not in text


def test_a_finished_pass_says_it_is_indexing() -> None:
    out = StringIO()
    bar = MineBar(out, disable=False, mininterval=0)
    bar.update({"done": 4, "total": 4, "mined": 2, "unchanged": 2, "failed": 0})
    bar.close()
    text = out.getvalue().replace("\r", "\n")
    assert "indexing the search" in text
    assert "4/4" in text
