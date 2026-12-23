"""The read-only agent turn the review pages play against the graph."""

from __future__ import annotations

import pytest

from koku.cli.agent_demo import play
from koku.cli.demo_page import DEMO_CSS, DEMO_HTML, DEMO_JS
from koku.engine.errors import EngineError


class _Graph:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def query(self, env_id: str, plan: str, params: dict[str, str], max_tokens: int) -> dict:
        self.calls.append(("query", plan, dict(params)))
        if plan == "why":
            return {
                "verdict": "SUFFICIENT",
                "nodes": [
                    {
                        "id": "S-1",
                        "type": "rule",
                        "text": "Wait for approval before a change to memory.",
                        "trust": 0.91,
                        "status": "active",
                    }
                ],
            }
        return {"verdict": "INSUFFICIENT", "nodes": []}

    def memory_explain(self, env_id: str, query: str, budget: int = 1200) -> dict:
        self.calls.append(("recall", query))
        return {"sufficiency": {"verdict": "INSUFFICIENT"}, "nodes": []}

    def memory_pointers(
        self, env_id: str, kind: str = "", topic: str = "", budget: int = 800
    ) -> dict:
        self.calls.append(("pointers", topic))
        return {
            "nodes": [
                {
                    "id": "PT-1",
                    "kind": "preference",
                    "text": "The team picked yarn.",
                    "trust": 0.4,
                    "status": "active",
                }
            ]
        }

    def memory_get(self, env_id: str, node_id: str, level: str = "node") -> dict:
        self.calls.append(("memory_get", node_id, level))
        return {
            "id": node_id,
            "kind": "preference",
            "text": "The team picked yarn.",
            "trust": 0.4,
            "status": "active",
        }

    def get_statement(self, env_id: str, statement_id: str, level: str) -> dict:
        self.calls.append(("get_statement", statement_id, level))
        return {
            "id": statement_id,
            "text": "Wait for approval.",
            "trust": 0.91,
            "status": "active",
            "evidence": [{"quote": "A change to memory waits for approval."}],
        }


def test_a_why_turn_searches_then_opens_the_evidence() -> None:
    graph = _Graph()
    body = play(graph, "env", "why", "why do we wait for approval?")
    tools = [turn.get("tool") for turn in body["turns"]]
    assert tools[0] == "ctx_search"
    assert "ctx_get" in tools
    assert ("get_statement", "S-1", "evidence") in graph.calls
    assert any(turn["who"] == "graph" and turn["says"] == "SUFFICIENT" for turn in body["turns"])
    quotes = [line["text"] for turn in body["turns"] for line in turn.get("lines", [])]
    assert "A change to memory waits for approval." in quotes


def test_a_miss_on_recall_does_not_open_evidence_and_says_so() -> None:
    body = play(_Graph(), "env", "recall", "what did I decide about the logger?")
    assert [turn.get("tool") for turn in body["turns"]] == ["ctx_recall", None, None]
    assert body["turns"][1]["says"] == "INSUFFICIENT"
    assert "does not fill the gap" in body["turns"][2]["says"]
    assert "does not add a teaching question" in body["note"]


def test_a_low_trust_pointer_is_a_lead() -> None:
    body = play(_Graph(), "env", "preferences", "")
    assert body["turns"][0]["tool"] == "ctx_pointers"
    assert any("lead" in str(turn["says"]) for turn in body["turns"])


def test_a_missing_subject_or_unknown_scenario_is_refused() -> None:
    graph = _Graph()
    with pytest.raises(EngineError) as missing:
        play(graph, "env", "edit", "  ")
    assert missing.value.code == "CTX-QRY-002"
    with pytest.raises(EngineError):
        play(graph, "env", "record", "no")
    assert graph.calls == []


def test_an_insufficient_graph_offers_a_mine_of_the_search() -> None:
    assert "turn.says === 'INSUFFICIENT'" in DEMO_JS
    assert "Mine this search" in DEMO_JS
    assert "Agents on this graph" in DEMO_JS
    assert "Connected" in DEMO_JS
    assert "/api/mine" in DEMO_JS


def test_play_names_itself_in_a_tooltip() -> None:
    assert 'aria-label="Play this turn"' in DEMO_HTML
    assert 'aria-describedby="demo-play-tip"' in DEMO_HTML
    assert "Nothing is stored, and no model is called." in DEMO_HTML
    assert "title=" not in DEMO_HTML
    assert ".icon-tip" in DEMO_CSS


def test_the_mine_result_says_what_happened_in_plain_words() -> None:
    assert 'role", "status"' in DEMO_JS or "setAttribute('role', 'status')" in DEMO_JS
    assert "No session matched this search, so there was nothing to read." in DEMO_JS
    assert "Not read by this pass: " in DEMO_JS
    assert "Ticked, not read by this pass: " in DEMO_JS
    assert "is not read yet" not in DEMO_JS  # the old wording, with raw source ids
    assert "Mined this search:" not in DEMO_JS


def test_the_mine_picker_stays_closed_until_asked() -> None:
    assert "Choose what to mine" in DEMO_JS
    assert "panel.hidden = true" in DEMO_JS
    assert "fillMine(panel)" in DEMO_JS
    assert "mine-open" in DEMO_JS
    assert "li.ready" in DEMO_CSS
    assert "This pass spends no model tokens." in DEMO_JS
    assert "up to 20,000 a run and 200,000 a day" in DEMO_JS


def test_an_edit_with_nothing_on_record_stops_after_the_pack() -> None:
    body = play(_Graph(), "env", "edit", "src/app.py")
    assert body["turns"][0]["args"] == {"anchor": "src/app.py"}
    assert body["turns"][1]["says"] == "INSUFFICIENT"
    assert "ctx_get" not in [turn.get("tool") for turn in body["turns"]]
