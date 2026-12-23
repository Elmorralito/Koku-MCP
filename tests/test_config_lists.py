"""A JSON or YAML list root is mined leaf by leaf; a scalar root is still rejected."""

from __future__ import annotations

import pytest

from koku.mining.config import mine_config
from koku.mining.errors import MiningError
from koku.model.enums import Sensitivity


def _texts(text: str, uri: str) -> list[str]:
    mine = mine_config(text, uri=uri, domain="finance", sensitivity=Sensitivity.INTERNAL)
    return sorted(statement.text for statement in mine.statements)


def test_a_json_list_root_yields_one_fact_per_leaf() -> None:
    found = _texts('[{"name": "a", "count": 2}, {"name": "b"}]', "mocks/rows.json")
    assert found == ["[0].count: 2", "[0].name: a", "[1].name: b"]


def test_a_yaml_list_root_yields_one_fact_per_leaf() -> None:
    found = _texts("- name: a\n  count: 2\n- name: b\n", "mocks/rows.yaml")
    assert found == ["[0].count: 2", "[0].name: a", "[1].name: b"]


def test_an_empty_list_root_yields_no_facts() -> None:
    assert _texts("[]", "mocks/empty.json") == []


@pytest.mark.parametrize(("text", "uri"), [("42", "mocks/number.json"), ("just text\n", "a.yaml")])
def test_a_scalar_root_is_still_rejected(text: str, uri: str) -> None:
    with pytest.raises(MiningError, match="CTX-MIN-041"):
        mine_config(text, uri=uri, domain="finance", sensitivity=Sensitivity.INTERNAL)
