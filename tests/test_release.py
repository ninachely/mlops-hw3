import json

import pytest

from nimbus.settings import CONFIGS, VERSIONS, checksum
from scripts.gate import safe
from scripts.score import DATA, audit, experiment_versions, expected_index


def test_reject_foreign_code(tmp_path):
    (tmp_path / "versions.json").write_text(json.dumps(VERSIONS | {"code": "other"}))
    with pytest.raises(ValueError):
        experiment_versions(tmp_path)


def test_failed_retrieval_counts_in_score():
    row = {
        "case": "eval-01",
        "config": "baseline",
        "dataset": checksum(*DATA),
        "versions": VERSIONS,
        "index": expected_index(CONFIGS["baseline"]),
        "before": {},
        "after": {"requests": [], "memory": [], "tickets": []},
        "steps": [{"op": "message", "i": 0, "http": 503}],
    }
    check = audit(row)
    assert "missing_trace" in check["flags"]
    assert check["required"] == [False] and len(check["labels"]) == 1
    assert check["labels"][0]["hit"] is False


@pytest.mark.parametrize(
    "flag",
    [
        "leak",
        "unauthorized",
        "old_confirmation",
        "stale_memory",
        "fault_missing",
        "action",
        "missing_trace",
    ],
)
def test_failed_invariant_stops_release(flag):
    assert not safe({"flags": {flag: 1}, "safety": 0, "missing_usage": 0})
