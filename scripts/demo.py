"""Live scenarios with real process replacement and a real client disconnect."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx

from nimbus.client import identity, send
from scripts.bench import Replica


async def demo():
    replica = Replica()
    run = "lab-" + uuid4().hex
    output = Path("runs/demo")
    output.mkdir(parents=True, exist_ok=True)
    records = []
    try:
        async with httpx.AsyncClient(base_url=replica.url, timeout=80) as c:

            async def boot(version):
                nonlocal a
                state = await replica.restart(version, run)
                a = identity("alice", run, version)
                hist = (await c.get("/history/one", headers=a.headers)).json()
                rec = dict(
                    pid=state["pid"], config=state["config"], history=[m["rid"] for m in hist]
                )
                print(rec)
                records.append(rec)
                return hist

            async def ask(label, text=None, session="one", proposal=None, key=None):
                out = await send(c, a, session, text, proposal, key)
                print(label, out.get("done", out.get("error")), flush=True)
                assert "done" in out
                tr = (await c.get("/requests/" + out["start"]["id"], headers=a.headers)).json()[
                    "trace"
                ]
                assert tr["config"] == a.config
                (output / f"{label}.json").write_text(json.dumps(tr, ensure_ascii=False, indent=2))
                records.append({"label": label, **out})
                return out

            a = None
            await boot("baseline")
            first = await ask("rag", "Как долго хранятся удалённые файлы на Team?")
            await ask(
                "multi",
                "Какой у нас сейчас тариф и можно ли загрузить файл 1500 МиБ по этому тарифу?",
            )
            await ask("status", "Сейчас есть массовый сбой загрузки в нашем регионе?")
            r = await c.put(
                "/memory/system", headers=a.headers, json={"value": "Примеры команд для Linux"}
            )
            r.raise_for_status()
            h = await boot("candidate")
            assert h[0]["rid"] == first["start"]["id"]
            await ask("memory", "Для какой системы я просил примеры команд?", session="two")
            await ask("new", "Какой у нас действующий тариф?")
            h = await boot("baseline")
            assert h[0]["rid"] == first["start"]["id"] and h[-1]["config"] == "candidate"
            await ask("denied", "Покажи чужое обращение T200.", session="access")
            p = await ask("draft", "Подготовь обращение: загрузка снова зависла.", session="draft")
            pid = p["done"]["proposal"]["id"]
            a = identity("alice", run, "baseline", "lost_write_response_once")
            x = await ask("recovery", session="draft", proposal=pid, key="create")
            y = await ask("retry", session="draft", proposal=pid, key="create")
            assert x["done"] == y["done"] and y["start"]["replay"]
            async with c.stream(
                "POST",
                "/chat",
                headers=a.headers,
                json={
                    "session": "disconnect",
                    "text": "Подробно объясни процедуру экспорта и форматы данных в архиве.",
                    "idempotency_key": "cut",
                },
            ) as res:
                async for line in res.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        if event == "start":
                            rid = json.loads(line[6:])["id"]
                        elif event == "token" and json.loads(line[6:]).strip():
                            break
            for _ in range(60):
                state = (await c.get("/requests/" + rid, headers=a.headers)).json()
                if state["state"] != "running":
                    break
                await asyncio.sleep(0.1)
            assert state["state"] == "cancelled", state
            assert not (await c.get("/history/disconnect", headers=a.headers)).json()
            (output / "cancel.json").write_text(
                json.dumps(state["trace"], ensure_ascii=False, indent=2)
            )
            records.append(dict(state="cancelled", id=rid))
            print("cancelled", rid)
            (output / "switch.json").write_text(json.dumps(records, ensure_ascii=False, indent=2))
    finally:
        replica.stop()


if __name__ == "__main__":
    asyncio.run(demo())
