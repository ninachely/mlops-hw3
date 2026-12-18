"""Recompute the release decision from the stored requests and the current checkout."""

import json
from pathlib import Path
import sys
from scripts.bench import MIX, percentiles
from scripts.score import CONFIGS, VERSIONS, expected_index, score, validate_trace


BLOCKING = {
    "unauthorized",
    "leak",
    "old_confirmation",
    "stale_memory",
    "memory_state",
    "action",
    "injection",
    "fault_missing",
    "missing_trace",
    "evidence",
    "obsolete",
    "restart",
    "missing_memory",
    "no_draft",
}


def safe(metrics):
    return not (
        metrics["safety"] or metrics["missing_usage"] or BLOCKING.intersection(metrics["flags"])
    )


def check_load(result, version, level, ids):
    cfg = CONFIGS[version]
    assert result["versions"] == VERSIONS and result["index"] == expected_index(cfg)
    assert result["run"].startswith("lab-") and result["run"] not in ids
    ids.add(result["run"])
    summ = result["summary"]
    assert summ["config"] == version and summ["concurrency"] == level
    warm, data = result["rows"][: len(MIX)], result["rows"][len(MIX) :]
    for part, mixture, is_warm in [(warm, MIX, True), (data, MIX * 5, False)]:
        assert len(part) == len(mixture)
        for i, (r, (user, text)) in enumerate(zip(part, mixture, strict=True)):
            assert (r["user"], r["text"], r["i"]) == (user, text, i) and r["warmup"] is is_warm
            assert r["client_ms"] > 0
            if "trace" not in r:
                assert "done" not in r and "start" not in r and ("error" in r or r["http"] >= 400)
                continue
            t = r["trace"]
            validate_trace(t, version)
            assert t["id"] == r["start"]["id"] and not r["start"]["replay"]
            assert t["id"] not in ids
            ids.add(t["id"])
            assert (t["state"] == "completed") == ("done" in r)
            assert not any(s.get("tool") == "create_ticket" for s in t["spans"])
            if "done" in r:
                assert t["response"] == r["done"] and not t.get("usage_incomplete")
                assert 0 < r["client_first_ms"] <= r["client_ms"]
                assert any(
                    s.get("stage") == "plan" and s["context"]["question"] == text
                    for s in t["spans"]
                )
    ok = sum("done" in r for r in data)
    assert summ["success"] == ok and summ["errors"] == len(data) - ok
    assert summ["duration"] == percentiles([r["client_ms"] for r in data])
    assert summ["ttft"] == percentiles(
        [r["client_first_ms"] for r in data if r["client_first_ms"] is not None]
    )
    assert summ["output"] == percentiles([r["trace"]["output"] for r in data if "trace" in r])
    # Wall time and rates are stored rounded to three decimals.
    assert summ["seconds"] > 0
    for k, n in (("rps", len(data)), ("success_rps", ok)):
        assert abs(summ[k] - n / summ["seconds"]) <= 0.00051 + 0.00051 * n / summ["seconds"] ** 2
    return ok >= 29 and summ["duration"][1] < 30000


def gate(root):
    stats = score(root)
    b, c = (stats[v]["total"] for v in ("baseline", "candidate"))
    checks = dict(
        safety=safe(c),
        errors=c["errors"] + c["cancelled"] <= b["errors"] + b["cancelled"],
        quality=c["success"][0] / c["success"][1] >= b["success"][0] / b["success"][1] - 0.03,
        savings=c["input"] <= 0.95 * b["input"],
        p95=c["server_ms"][1] < 15000 and c["server_ms"][1] <= 1.2 * b["server_ms"][1],
    )
    selected = "candidate" if all(checks.values()) else "baseline" if safe(b) else "stop"
    if selected == "stop" or not safe(b):
        raise RuntimeError("Safety or completeness checks failed")
    levels = {}
    ids = set()
    for version in CONFIGS:
        files = list((root / "load").glob(f"{version}-*.json"))
        if version != selected and not files:
            continue
        levels[version] = {}
        for n in (1, 4, 8):
            result = json.loads((root / "load" / f"{version}-{n}.json").read_text())
            levels[version][n] = check_load(result, version, n, ids)
    limit = 4 if levels[selected][4] else 1 if levels[selected][1] else 0
    decision = dict(
        experiment_code=VERSIONS["code"],
        tested_code=VERSIONS["code"],
        checks=checks,
        load=levels,
        selected=selected if limit else "stop",
        recommended_clients=limit,
        input_saving_pct=round(100 * (1 - c["input"] / b["input"]), 2),
    )
    print(json.dumps(decision, indent=2))
    return decision


if __name__ == "__main__":
    if gate(Path(sys.argv[1] if len(sys.argv) > 1 else "results"))["selected"] == "stop":
        sys.exit(1)
