import argparse
import asyncio
import json
import time
from uuid import uuid4

import httpx

from .settings import ACTIVE, API, STATE, Actor


def identity(name, run="live", config=ACTIVE, fault=""):
    return Actor(
        **next(i for i in STATE["identities"] if i["user_id"] == name),
        run=run,
        config=config,
        fault=fault,
    )


async def send(client, a, session, text=None, proposal=None, key=None, show=False):
    data = dict(session=session, idempotency_key=key or uuid4().hex)
    if proposal:
        data["proposal_id"] = proposal
    else:
        data["text"] = text
    start = time.perf_counter()
    out = dict(client_first_ms=None)
    async with client.stream(
        "POST", "/confirm" if proposal else "/chat", json=data, headers=a.headers, timeout=75
    ) as r:
        out["http"] = r.status_code
        if r.status_code == 200:
            async for line in r.aiter_lines():
                if line.startswith("event: "):
                    kind = line[7:]
                elif line.startswith("data: "):
                    value = json.loads(line[6:])
                    if kind == "token":
                        if value.strip() and out["client_first_ms"] is None:
                            out["client_first_ms"] = round((time.perf_counter() - start) * 1000, 3)
                        if show:
                            print(value, end="", flush=True)
                    else:
                        out[kind] = value
    out["client_ms"] = round((time.perf_counter() - start) * 1000, 3)
    if show:
        print()
    return out


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("op", choices=["ask", "confirm", "put", "delete", "history", "trace"])
    parser.add_argument("args", nargs="*")
    parser.add_argument("--user", default="alice")
    parser.add_argument("--session", default="demo")
    parser.add_argument("--key")
    v = parser.parse_args()
    a = identity(v.user)
    async with httpx.AsyncClient(base_url=API, headers=a.headers) as c:
        if v.op in ("ask", "confirm"):
            out = await send(
                c,
                a,
                v.session,
                **{("text" if v.op == "ask" else "proposal"): v.args[0]},
                key=v.key,
                show=True,
            )
            out.get("done", {}).pop("text", None)
        elif v.op == "put":
            out = (await c.put("/memory/" + v.args[0], json={"value": v.args[1]})).json()
        elif v.op == "delete":
            out = (await c.delete("/memory/" + v.args[0])).json()
        else:
            out = (
                await c.get(
                    "/history/" + v.session if v.op == "history" else "/requests/" + v.args[0]
                )
            ).json()
        print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
