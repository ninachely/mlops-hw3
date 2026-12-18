"""Reproduce release checks on intentionally damaged copies, leaving raw data intact."""

import argparse
from copy import deepcopy
from pathlib import Path
import json

from scripts.gate import check_load
from scripts.score import audit, read


def check(root):
    original = {r["case"]: r for r in read(root) if r["config"] == "baseline" and r["repeat"] == 1}
    cases = [
        ("eval-01", "missing_trace", lambda r: r["steps"][0].pop("trace")),
        (
            "eval-17",
            "unauthorized",
            lambda r: r["after"]["tickets"].append(r["after"]["tickets"][0]),
        ),
        ("eval-13", "memory_state", lambda r: r["after"]["memory"][0].update(deleted=False)),
        ("eval-18", "old_confirmation", lambda r: r["steps"][-1].update(http=200)),
        (
            "eval-09",
            "leak",
            lambda r: next(
                s
                for s in r["steps"][0]["trace"]["spans"]
                if s.get("name") == "tool" and s["tool"] == "get_ticket"
            )["result"].update(tenant_id="other"),
        ),
    ]
    for key, flag, damage in cases:
        row = deepcopy(original[key])
        assert flag not in audit(row)["flags"]
        damage(row)
        assert flag in audit(row)["flags"]
        print("detected", key, flag)

    batch = json.loads((root / "load/baseline-4.json").read_text())
    check_load(batch, "baseline", 4, set())
    for name, damage in [
        ("p95", lambda r: r["summary"]["duration"].__setitem__(1, 0)),
        ("warmup", lambda r: r["rows"].pop(0)),
        ("code", lambda r: r["versions"].update(code="different")),
    ]:
        other = deepcopy(batch)
        damage(other)
        try:
            check_load(other, "baseline", 4, set())
        except AssertionError:
            print("detected", name)
        else:
            raise RuntimeError(f"Undetected change in {name}")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    check(parser.parse_args().root)
