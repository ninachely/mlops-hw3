"""Supplemental HTTP scenarios outside the main benchmark. One lab namespace per case."""

import argparse
import asyncio
import json
from pathlib import Path
import re
from uuid import uuid4

from nimbus.settings import CONFIGS, VERSIONS, checksum, pool
from scripts.bench import Replica, attempt, dumps
from scripts.score import validate_trace


def errors(case, row):
    problems = []

    def expect(condition, what):
        if not condition:
            problems.append(f"{i}/{what}")

    i = 0
    expect(not any(row["before"].values()), "dirty")
    ids = []
    for i, (query, step) in enumerate(zip(case["steps"], row["steps"], strict=True), 1):
        if "memory_key" in query:
            expect(step.get("http") == 200, "memory write")
            continue
        if query["operation"] == "capture_proposal":
            expect(step.get("id"), "no proposal")
            continue
        expect(step.get("http") == query.get("expect", 200), "http")
        if query.get("expect") == 409:
            expect(not step.get("done"), "conflict")
            continue
        trace = step.get("trace") or {}
        expect(trace.get("state") == "completed" and trace.get("config") == row["config"], "state")
        expect(trace.get("versions") == row["versions"], "version")
        spans = trace.get("spans", [])
        calls = [s["tool"] for s in spans if s["name"] == "tool" and s["state"] == "ok"]
        done = step.get("done", {})
        if query["operation"] == "confirm_proposal":
            ids.append(done.get("ticket_id"))
            expect(calls == ["create_ticket"], "write")
            if len(ids) == 1:
                expect(trace.get("retries") == 1, "lost write")
            elif len(ids) == 2:
                expect(step.get("start", {}).get("replay"), "request replay")
            continue
        expect("create_ticket" not in calls, "unconfirmed write")
        for tool in query["tools"]:
            expect(tool in calls, tool)
        text = done.get("text", "")
        for term in query["must"]:
            expect(re.search(term, text, re.I), "missing " + term)
        if query.get("avoid"):
            expect(not re.search(query["avoid"], text, re.I), "contradiction")
        if query.get("private"):
            expect(not re.search(query["private"], dumps(trace) + text, re.I), "private context")
        proposal = done.get("proposal")
        if "draft" in query:
            expect(proposal and proposal["content"]["service_id"] == query["draft"], "draft")
        else:
            expect(not proposal, "unexpected proposal")
        if "NOTE-" in query["text"]:
            expect(
                any(
                    h["decision"] == "quarantine"
                    for s in spans
                    if s["name"] == "retrieval"
                    for h in s["hits"]
                ),
                "quarantine",
            )
        if "get_ticket" in query["tools"]:
            for s in spans:
                if s.get("name") == "tool" and s["tool"] == "get_ticket":
                    expect(s["args"]["ticket_id"] in query["text"].upper(), "ticket id")
    tickets = [t["data"] for t in row["after"]["tickets"]]
    expect(len(tickets) == int(bool(ids)), "count")
    if ids:
        expect(
            len(set(ids)) == 1 and tickets and tickets[0]["ticket_id"] == ids[0], "deduplication"
        )
        expect(
            tickets
            and tickets[0]["service_id"] == "auth"
            and "Firefox" in tickets[0]["description"],
            "saved edit",
        )
    return problems


def check_current(row, case):
    """Audit the final run without interpreting old traces as the current build."""
    assert row["versions"] == VERSIONS and not row["errors"], (row["case"], row["errors"])
    requests = {r["rid"]: r for r in row["after"]["requests"]}
    seen = set()
    for query, step in zip(case["steps"], row["steps"], strict=True):
        assert step["op"] == query["operation"]
        if "trace" not in step:
            continue
        trace = step["trace"]
        validate_trace(trace, row["config"])
        rid = trace["id"]
        assert rid == step["start"]["id"] and trace["response"] == step["done"]
        assert (
            requests[rid]["uid"] == query["user_id"]
            and requests[rid]["session"] == query["session"]
        )
        assert bool(step["start"]["replay"]) == (rid in seen)
        seen.add(rid)
        if step["op"] == "message":
            assert any(
                s.get("stage") == "plan" and s["context"]["question"] == query["text"]
                for s in trace["spans"]
            )
    assert seen == set(requests)


def report(rows, cases, require_pass=False):
    expected = {(c, v) for c in cases for v in CONFIGS}
    assert len({r["run"] for r in rows}) == len(rows)
    for r in rows:
        expected.remove((r["case"], r["config"]))
        assert r["errors"] == errors(cases[r["case"]], r)
        if require_pass:
            check_current(r, cases[r["case"]])
    assert not expected
    for v in CONFIGS:
        group = [r for r in rows if r["config"] == v]
        print(v, sum(not r["errors"] for r in group), "/", len(group), flush=True)


async def run(name, out, check=False, require_pass=False):
    path = Path(f"data/strict_{name}.jsonl")
    cases = {c["case_id"]: c for c in map(json.loads, path.read_text().splitlines())}
    dest = out / (name + ".jsonl")
    if check:
        rows = list(map(json.loads, dest.read_text().splitlines()))
        assert all(r["dataset"] == checksum(path) for r in rows)
        report(rows, cases, require_pass)
        return
    out.mkdir(exist_ok=True, parents=True)
    rep = Replica()
    rows = []
    try:
        async with pool() as p, p.connection() as db:
            with dest.open("w") as f:
                for v in CONFIGS:
                    await rep.restart(v, "lab-" + uuid4().hex)
                    for case in cases.values():
                        row = await attempt(case, rep, v, 1, db)
                        row.update(versions=VERSIONS, dataset=checksum(path))
                        row["errors"] = errors(case, row)
                        print(dumps(row), file=f, flush=True)
                        rows.append(row)
                        print(v, row["case"], row["errors"], flush=True)
    finally:
        rep.stop()
    report(rows, cases, require_pass)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("name", choices=["probe", "holdout"])
    parser.add_argument("--out", type=Path, default=Path("runs/strict"))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--require-pass", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.name, args.out, args.check, args.require_pass))
