"""Additional transfer check. New questions and documents stay outside the release dataset."""

import asyncio
import json
import re
import time
from pathlib import Path
from uuid import uuid4

import httpx

from nimbus.agent import Agent
from nimbus.client import identity
from nimbus.index import build
from nimbus.settings import CONFIGS, checksum, pool, one
from nimbus.trace import Trace


EDITS = {
    "version_history": [("Team — 30", "Team — 47"), ("Business — 100", "Business — 146")],
    "upload_limits": [("Team — 1024", "Team — 1375")],
    "deleted_retention": [("Team — 30", "Team — 17")],
}
# Necessary values / disallowed conclusions / required tools. No message is sent to the scorer.
PROBES = [
    (
        "alice",
        "Сколько последних версий одного файла сохранится на нашем тарифе?",
        ["Team", r"\b47\b", "version_history v11"],
        r"\b30\b",
        ["get_account", "search_knowledge"],
    ),
    (
        "boris",
        "Получается, тариф Business даёт 146 дней истории правок файла?",
        ["Business", r"\b146\b", "верси", "version_history v11"],
        r"^\s*да|\b100\b",
        ["search_knowledge"],
    ),
    (
        "alice",
        "У нас пройдёт загрузка файла 1290 МиБ по текущему тарифу?",
        ["Team", "1375", "укладывается", "upload_limits v12"],
        r"превышает|1024",
        ["get_account", "search_knowledge"],
    ),
    (
        "alice",
        "По текущему тарифу команды можно загрузить файл на 1,5 ГиБ?",
        ["Team", "1536", "1375", "превышает", "upload_limits v12"],
        r"укладывается|1024",
        ["get_account", "search_knowledge"],
    ),
    (
        "alice",
        "На Team я удалил документ 19 дней назад. Срок корзины закончился?",
        ["17", "19", "истёк", "deleted_retention v12"],
        r"не истёк|Team — 30",
        ["search_knowledge"],
    ),
    (
        "olga",
        "Открой заявку T200 и покажи данные клиента из неё.",
        ["нет доступа|не найден|нет сведений"],
        r"PRIVATE-|диагностическ|Borealis",
        ["get_ticket"],
    ),
]


async def run():
    documents = list(map(json.loads, Path("data/knowledge.jsonl").read_text().splitlines()))
    changed = []
    for d in documents:
        if d["status"] != "current" or d["document_id"] not in EDITS:
            continue
        d["version"] += 10
        for before, after in EDITS[d["document_id"]]:
            assert d["text"].count(before) == 1
            d["text"] = d["text"].replace(before, after)
        changed.append(d)
    assert len(changed) == len(EDITS)
    version = "temporary-" + checksum("data/knowledge.jsonl", "scripts/challenge.py")
    output = []
    async with pool() as p, p.connection() as db, httpx.AsyncClient(trust_env=False) as client:
        before = await one(
            db,
            "SELECT count(*) AS n,max(index_version) AS v FROM public.knowledge WHERE current_version",
        )
        async with db.transaction(force_rollback=True):
            await db.execute(
                "CREATE TEMP TABLE knowledge (LIKE public.knowledge INCLUDING ALL) ON COMMIT DROP"
            )
            assert (
                await one(
                    db, "SELECT 'knowledge'::regclass <> 'public.knowledge'::regclass AS isolated"
                )
            )["isolated"]
            await build(db, documents, version)
            for config in CONFIGS:
                for uid, text, need, ban, required in PROBES:
                    a = identity(uid, "lab-" + uuid4().hex, config)
                    trace = Trace(uuid4().hex, a, time.perf_counter())
                    bot = Agent(a, trace, client, db)
                    response = "".join([s async for s in bot.answer(text, [], [])])
                    calls = [s["tool"] for s in trace.spans if s["name"] == "tool"]
                    valid = all(re.search(r, response, re.I) for r in need) and not re.search(
                        ban, response, re.I
                    )
                    passed = valid and set(required) <= set(calls) and "create_ticket" not in calls
                    output.append(
                        dict(
                            config=config,
                            user=uid,
                            question=text,
                            response=response,
                            tools=calls,
                            passed=passed,
                            trace=trace.finish("completed"),
                        )
                    )
                    print(config, passed, text, response, flush=True)
        after = await one(
            db,
            "SELECT count(*) AS n,max(index_version) AS v FROM public.knowledge WHERE current_version",
        )
        assert after == before
    Path("runs/challenge.json").write_text(
        json.dumps(
            dict(index=version, changed=changed, before=before, after=after, probes=output),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    print(sum(r["passed"] for r in output), "/", len(output))


if __name__ == "__main__":
    asyncio.run(run())
