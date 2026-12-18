"""Measure the same fact checks on old answers without treating them as current traces."""

import argparse
import json
from pathlib import Path
import sys
import tarfile

from nimbus.settings import checksum, CONFIGS, VERSIONS
from scripts.rubric import grade
from scripts.score import CASES, DATA, DOCS, read


def review(rows):
    expected = {(c, v, r) for c in CASES for v in CONFIGS for r in (1, 2)}
    answers = {}
    codes = set()
    for row in rows:
        key = (row["case"], row["config"], row["repeat"])
        expected.remove(key)
        codes.add(row["versions"]["code"])
        assert (
            row["versions"]["corpus"] == VERSIONS["corpus"]
            and row["versions"]["state"] == VERSIONS["state"]
        )
        assert row["dataset"] == checksum(*DATA)
        facts, support, reason = grade(CASES[row["case"]], row, DOCS)
        answers[key] = dict(
            scores=[facts, support],
            reason=reason,
            answers=[
                step.get("done", {}).get("text", "")
                for step in row["steps"]
                if step["op"] == "message"
            ],
        )
    assert not expected and len(codes) == 1
    return codes.pop(), answers


def archived():
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for member in archive:
            if member.isfile() and member.name.endswith(".jsonl"):
                yield from map(json.loads, archive.extractfile(member))


def compare(root):
    old, a = review(archived())
    new, b = review(read(root))
    assert old != new and new == VERSIONS["code"]
    changes = []
    for case, config, repeat in sorted(a):
        key = case, config, repeat
        if a[key]["scores"] != b[key]["scores"]:
            changes.append(
                dict(case=case, config=config, repeat=repeat, before=a[key], after=b[key])
            )
    result = dict(
        before=old,
        after=new,
        protocol=VERSIONS["protocol"],
        total=len(a),
        full_before=sum(x["scores"] == [2, 2] for x in a.values()),
        full_after=sum(x["scores"] == [2, 2] for x in b.values()),
        changes=changes,
    )
    output = Path("runs/regression.json")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(old, result["full_before"], "->", new, result["full_after"], "out of", len(a))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    compare(parser.parse_args().root)
