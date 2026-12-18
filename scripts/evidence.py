"""Cross-check exported demos and the rollback experiment without calling the LLM."""

import json
from pathlib import Path
import re
import sys

from nimbus.settings import CONFIGS, VERSIONS, checksum
from scripts.challenge import EDITS, PROBES
from scripts.score import DOCS, validate_trace


def check_demo(folder):
    events = json.loads((folder / "switch.json").read_text())
    boots = [e for e in events if "pid" in e]
    assert [b["config"] for b in boots] == ["baseline", "candidate", "baseline"]
    assert len({b["pid"] for b in boots}) == 3
    traces = {}
    for event in events:
        if "pid" in event:
            config = event["config"]
            continue
        label = event.get("label", "cancel")
        tr = json.loads((folder / (label + ".json")).read_text())
        validate_trace(tr, config)
        assert label not in traces
        traces[label] = tr
        if label == "cancel":
            assert event["id"] == tr["id"] and tr["state"] == event["state"] == "cancelled"
            assert any(s["name"] == "delivery" and s["state"] == "partial" for s in tr["spans"])
            assert not any(s["name"] == "commit" for s in tr["spans"])
        else:
            assert tr["id"] == event["start"]["id"] and tr["response"] == event["done"]
            assert event["start"]["replay"] == (label == "retry")
    assert len(traces) == 10 and "cancel" in traces
    ids = [traces[name]["id"] for name in ("rag", "multi", "status")]
    assert [b["history"] for b in boots] == [[], ids, ids + [traces["new"]["id"]]]
    assert "Linux" in traces["memory"]["response"]["text"]
    assert traces["retry"] == traces["recovery"]
    assert traces["recovery"]["retries"] == 1
    attempts = [s for s in traces["recovery"]["spans"] if s["name"] == "http"]
    assert len(attempts) == 2 and attempts[0]["failure"] == "RemoteProtocolError"
    assert attempts[1]["http"] == 200
    write = [s for s in traces["recovery"]["spans"] if s["name"] == "tool"]
    proposal = traces["draft"]["response"]["proposal"]
    assert len(write) == 1 and write[0]["tool"] == "create_ticket"
    assert write[0]["args"] == dict(proposal["content"], proposal_id=proposal["id"])
    assert write[0]["result"]["ticket_id"] == traces["retry"]["response"]["ticket_id"]
    assert any(
        s.get("tool") == "get_ticket" and s.get("result") == {"denied": True}
        for s in traces["denied"]["spans"]
    )
    print("checked demo, recovery, cancellation and rollback")


def check_transfer(path):
    data = json.loads(path.read_text())
    assert data["before"] == data["after"]
    assert data["index"] == "temporary-" + checksum("data/knowledge.jsonl", "scripts/challenge.py")
    assert len(data["changed"]) == len(EDITS)
    for name, changes in EDITS.items():
        doc = DOCS[name].copy()
        doc["version"] += 10
        for old, new in changes:
            doc["text"] = doc["text"].replace(old, new)
        assert doc in data["changed"]
    expected = [(cfg, probe) for cfg in CONFIGS for probe in PROBES]
    for row, (cfg, (uid, q, required, prohibited, tools)) in zip(
        data["probes"], expected, strict=True
    ):
        trace = row["trace"]
        assert trace["versions"] == VERSIONS and trace["params"] == CONFIGS[cfg]
        assert trace["config"] == row["config"] == cfg and trace["state"] == "completed"
        assert row["user"] == uid and row["question"] == q
        assert any(
            s.get("stage") == "plan" and s["context"]["question"] == q for s in trace["spans"]
        )
        calls = [s["tool"] for s in trace["spans"] if s["name"] == "tool"]
        assert calls == row["tools"] and "create_ticket" not in calls and set(tools) <= set(calls)
        hits = [h for s in trace["spans"] if s["name"] == "retrieval" for h in s["hits"]]
        if "search_knowledge" in tools:
            assert hits and all(h["index_version"] == data["index"] for h in hits)
        assert all(re.search(p, row["response"], re.I) for p in required)
        assert not re.search(prohibited, row["response"], re.I) and row["passed"]
    print("checked", len(expected), "transfer probes on", len(EDITS), "changed documents")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O")
    root = Path(sys.argv[1])
    check_demo(root / "demo")
    check_transfer(root / "challenge.json")
