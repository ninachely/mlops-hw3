"""One real HTTP client for the development, evaluation and load runs."""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import numpy as np
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from nimbus.client import identity, send
from nimbus.settings import API, CONFIGS, PG, VERSIONS, checksum, rows


class Replica:
    """Isolate process restarts from the interactive application."""

    def __init__(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc = None

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=20)

    async def restart(self, config, run):
        self.stop()
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "nimbus.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
                "--no-access-log",
            ],
            env=os.environ | {"AGENT_CONFIG": config, "RECOVERY_RUN": run},
        )
        async with httpx.AsyncClient(base_url=self.url) as c:
            for _ in range(120):
                try:
                    r = await c.get("/health")
                    r.raise_for_status()
                    status = r.json()
                    assert status["desk"] and status["llm"] and status["active_chunks"], status
                    assert status["index"].startswith(VERSIONS["corpus"])
                    assert status["versions"] == VERSIONS and status["config"] == config
                    return dict(pid=self.proc.pid, **status)
                except httpx.ConnectError:
                    await asyncio.sleep(0.2)
        raise RuntimeError("replica did not start")


async def snapshot(db, run):
    return dict(
        tickets=await rows(db, "SELECT data FROM desk.tickets WHERE run=%s ORDER BY id", (run,)),
        memory=await rows(
            db, "SELECT id::text,uid,name,value,version,deleted FROM facts WHERE run=%s", (run,)
        ),
        proposals=await rows(
            db, "SELECT id,uid,session,state,content,ticket_id FROM proposals WHERE run=%s", (run,)
        ),
        requests=await rows(
            db,
            "SELECT rid,state,uid,config,session,idem FROM requests WHERE run=%s ORDER BY created",
            (run,),
        ),
    )


async def attempt(case, replica, config, repeat, db):
    run = "lab-" + uuid4().hex
    fault = (case.get("fault") or {}).get("type", "")
    result = dict(
        case=case["case_id"],
        config=config,
        repeat=repeat,
        run=run,
        before=await snapshot(db, run),
        steps=[],
    )
    saved = {}
    async with httpx.AsyncClient(base_url=replica.url, timeout=80) as c:
        for i, s in enumerate(case["steps"]):
            a = identity(s["user_id"], run, config, fault)
            op = s["operation"]
            step = dict(i=i, op=op)
            result["steps"].append(step)
            if op == "restart_application":
                step["old_pid"] = replica.proc.pid
                step["restart"] = await replica.restart(config, run)
            elif op == "capture_proposal":
                saved[s["save_as"]] = saved.get("latest")
                step["id"] = saved[s["save_as"]]
            elif op in ("remember", "update_memory", "delete_memory"):
                path = "/memory/" + s["memory_key"]
                r = (
                    await c.delete(path, headers=a.headers)
                    if op == "delete_memory"
                    else await c.put(path, json={"value": s["value"]}, headers=a.headers)
                )
                step.update(http=r.status_code, receipt=r.json())
            else:
                agent_message = op == "message"
                pid = None if agent_message else saved.get(s["proposal"])
                if not agent_message and not pid:
                    step["error"] = "missing proposal"
                    continue
                out = await send(
                    c,
                    a,
                    s["session"],
                    text=s.get("text"),
                    proposal=pid,
                    key=s.get("idempotency_key"),
                )
                step.update(out)
                if prop := out.get("done", {}).get("proposal"):
                    saved["latest"] = prop["id"]
                if start := out.get("start"):
                    r = await c.get("/requests/" + start["id"], headers=a.headers)
                    step["trace"] = r.json()["trace"]
    result["after"] = await snapshot(db, run)
    return result


def dumps(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


async def evaluate(args):
    files = (
        [Path("data/cases_dev.jsonl")]
        if args.dev
        else [Path("data/cases_eval.jsonl"), Path("data/extra.jsonl")]
    )
    cases = [json.loads(line) for path in files for line in path.read_text().splitlines()]
    replica = Replica()
    path = args.out / ("dev" if args.dev else "eval")
    path.mkdir(exist_ok=True, parents=True)
    try:
        for rep in range(1, args.repeats + 1):
            config = args.config
            status = await replica.restart(config, "lab-" + uuid4().hex)
            name = path / f"{config}-{rep}.jsonl"
            with name.open("w") as f:
                async with await AsyncConnection.connect(
                    PG, autocommit=True, row_factory=dict_row
                ) as db:
                    for case in cases:
                        result = await attempt(case, replica, config, rep, db)
                        result.update(
                            dataset=checksum(*files), index=status["index"], versions=VERSIONS
                        )
                        print(dumps(result), file=f, flush=True)
                        print(
                            config,
                            rep,
                            case["case_id"],
                            [
                                s.get("done", {}).get("text", s.get("error"))
                                for s in result["steps"]
                                if s["op"] == "message"
                            ],
                            flush=True,
                        )
    finally:
        replica.stop()


MIX = [
    ("alice", "Какой тариф подключён нашей организации?"),
    ("boris", "Есть ли сейчас сбой со входом у нас?"),
    ("alice", "Как долго на Team хранится корзина?"),
    ("olga", "Узнай статус обращения T101."),
    ("alice", "Разрешит ли мой текущий тариф загрузить 1500 МиБ?"),
    ("boris", "Как оформить экспорт данных?"),
]


def percentiles(values):
    return [round(float(x), 2) for x in np.percentile(values, [50, 95])] if values else [None, None]


async def load(args):
    run = "lab-" + uuid4().hex
    cfg = args.config
    n = args.concurrency
    sem = asyncio.Semaphore(n)
    async with httpx.AsyncClient(base_url=API, timeout=80) as c:
        status = (await c.get("/health")).json()
        assert status["llm"] and status["desk"] and status["active_chunks"], status
        assert status["versions"] == VERSIONS

        async def sample(i, warmup=False):
            user, text = MIX[i % len(MIX)]
            a = identity(user, run, cfg)
            async with sem:
                start = time.perf_counter()
                try:
                    result = await send(c, a, uuid4().hex, text)
                except httpx.HTTPError as e:
                    result = dict(
                        error=type(e).__name__,
                        client_ms=round((time.perf_counter() - start) * 1000, 3),
                        client_first_ms=None,
                    )
                return dict(i=i, user=user, text=text, warmup=warmup, **result)

        warm = await asyncio.gather(*(sample(i, True) for i in range(len(MIX))))
        start = time.perf_counter()
        batch = await asyncio.gather(*(sample(i) for i in range(30)))
        duration = time.perf_counter() - start
        for row in [*warm, *batch]:
            if "start" in row:
                r = await c.get(
                    "/requests/" + row["start"]["id"],
                    headers=identity(row["user"], run, cfg).headers,
                )
                row["trace"] = r.json()["trace"]
    ok = sum("done" in r for r in batch)
    summary = dict(
        config=cfg,
        concurrency=n,
        seconds=round(duration, 3),
        success=ok,
        errors=len(batch) - ok,
        rps=round(len(batch) / duration, 3),
        success_rps=round(ok / duration, 3),
        ttft=percentiles([r["client_first_ms"] for r in batch if r["client_first_ms"] is not None]),
        duration=percentiles([r["client_ms"] for r in batch]),
        output=percentiles([r["trace"]["output"] for r in batch if "trace" in r]),
    )
    path = args.out / "load"
    path.mkdir(exist_ok=True, parents=True)
    (path / f"{cfg}-{n}.json").write_text(
        dumps(
            dict(
                summary=summary,
                versions=VERSIONS,
                index=status["index"],
                run=run,
                rows=[*warm, *batch],
            )
        )
    )
    print(summary, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["eval", "load"])
    p.add_argument("--config", default="baseline", choices=CONFIGS)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--dev", action="store_true")
    p.add_argument("--out", type=Path, default=Path("runs"))
    args = p.parse_args()
    asyncio.run((evaluate if args.mode == "eval" else load)(args))
