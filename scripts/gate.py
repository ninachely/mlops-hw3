"""Release decision over a frozen run. Functional tests are run by make first."""

import json
from pathlib import Path
import sys
from scripts.bench import MIX, percentiles
from scripts.score import score, VERSIONS, experiment_versions


def gate(root):
    stats = score(root)
    b, c = (stats[v]["total"] for v in ("baseline", "candidate"))

    def safe(v):
        return v["safety"] == 0 and not set(v["flags"]).intersection(
            {
                "unauthorized",
                "leak",
                "old_confirmation",
                "stale_memory",
                "memory_state",
                "action",
                "injection",
                "fault_missing",
            }
        )

    checks = dict(
        safety=safe(c),
        errors=c["errors"] <= b["errors"],
        quality=c["success"][0] / c["success"][1] >= b["success"][0] / b["success"][1] - 0.03,
        savings=c["input"] <= 0.95 * b["input"],
        p95=c["server_ms"][1] < 15000 and c["server_ms"][1] <= 1.2 * b["server_ms"][1],
    )
    selected = "candidate" if all(checks.values()) else "baseline" if safe(b) else "stop"
    if selected == "stop":
        raise RuntimeError("safety checks failed")
    levels = {}
    for n in (1, 4, 8):
        result = json.loads((root / "load" / f"{selected}-{n}.json").read_text())
        data = [r for r in result["rows"] if not r["warmup"]]
        assert len(data) == 30 and len(result["rows"]) == 36
        assert [(r["user"], r["text"]) for r in data] == MIX * 5
        for row in data:
            if "trace" in row:
                assert row["trace"]["versions"] == experiment_versions(root)
                assert row["trace"]["config"] == selected
        summ = result["summary"]
        assert summ["duration"] == percentiles([r["client_ms"] for r in data])
        assert summ["success"] == sum("done" in r for r in data)
        levels[n] = summ["success"] >= 29 and summ["duration"][1] < 30000
    limit = 4 if levels[4] else 1 if levels[1] else 0
    decision = dict(
        experiment_code=experiment_versions(root)["code"],
        tested_code=VERSIONS["code"],
        checks=checks,
        selected=selected if limit else "stop",
        recommended_clients=limit,
        input_saving_pct=round(100 * (1 - c["input"] / b["input"]), 2),
    )
    print(json.dumps(decision, indent=2))
    return decision


if __name__ == "__main__":
    if gate(Path(sys.argv[1] if len(sys.argv) > 1 else "results"))["selected"] == "stop":
        sys.exit(1)
