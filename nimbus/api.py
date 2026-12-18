import asyncio
import logging
import os
import time
from contextlib import aclosing, asynccontextmanager
from uuid import uuid4

import anyio
import httpx
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Path
from fastapi.responses import FileResponse, StreamingResponse
from psycopg.types.json import Jsonb

from .agent import Agent, Stop, compact
from .contracts import Chat, Command, Confirm, Fact
from .index import encoder, recall, revision, write_fact
from .settings import ACTIVE, COMMON, DOMAIN, LLM, VERSIONS, actor, one, pool, rows
from .trace import Trace


@asynccontextmanager
async def lifespan(app):
    async with pool() as p, httpx.AsyncClient(trust_env=False) as client:
        app.state.pool = p
        app.state.http = client
        app.state.limit = asyncio.Semaphore(COMMON["parallel"])
        async with p.connection() as db:
            # One application replica. Mark abandoned requests after a hard restart.
            await db.execute(
                """UPDATE requests SET state='cancelled' WHERE state='running'
                AND run=%s""",
                (os.getenv("RECOVERY_RUN", "live"),),
            )
        encoder()
        yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    async with app.state.pool.connection() as db:
        data = await one(
            db,
            """SELECT count(*) AS active_chunks, max(index_version) AS index,
            (SELECT extversion FROM pg_extension WHERE extname='vector') AS pgvector,
            current_setting('server_version') AS postgres FROM knowledge WHERE current_version""",
        )
    for name, url in [("desk", DOMAIN + "/health"), ("llm", LLM + "/models")]:
        try:
            headers = {}
            if name == "llm" and os.getenv("LLM_KEY"):
                headers["Authorization"] = "Bearer " + os.environ["LLM_KEY"]
            r = await app.state.http.get(url, timeout=3, headers=headers)
            data[name] = r.is_success and bool(
                r.json().get("accounts" if name == "desk" else "data")
            )
            if name == "llm" and data[name]:
                data["model"] = next(
                    (m["id"] for m in r.json()["data"] if m.get("id") == COMMON["model"]), None
                )
                data[name] = bool(data["model"])
        except (httpx.HTTPError, ValueError):
            data[name] = False
    return dict(**data, config=ACTIVE, versions=VERSIONS)


@app.put("/memory/{key}")
async def remember(body: Fact, key: str = Path(pattern=r"^[\w-]{1,60}$"), a=Depends(actor)):
    async with app.state.pool.connection() as db:
        return await write_fact(db, a, key, body.value)


@app.delete("/memory/{key}")
async def forget(key: str, a=Depends(actor)):
    async with app.state.pool.connection() as db:
        return await write_fact(db, a, key, None)


@app.get("/history/{session}")
async def history(session: str, a=Depends(actor)):
    async with app.state.pool.connection() as db:
        return await rows(
            db,
            """SELECT rid,question,answer,config FROM requests JOIN messages USING(rid)
             WHERE run=%s AND uid=%s AND session=%s ORDER BY created""",
            (*a.owner, session),
        )


@app.get("/requests/{rid}")
async def request_state(rid: str, a=Depends(actor)):
    async with app.state.pool.connection() as db:
        row = await one(
            db,
            "SELECT state,config,result,trace FROM requests WHERE run=%s AND uid=%s AND rid=%s",
            (*a.owner, rid),
        )
        if not row:
            raise HTTPException(404)
        return row


@app.get("/traces")
async def recent(a=Depends(actor)):
    async with app.state.pool.connection() as db:
        return await rows(
            db,
            """SELECT rid,state,config,created,trace->'total_ms' AS ms
           FROM requests WHERE run=%s AND uid=%s ORDER BY created DESC LIMIT 50""",
            a.owner,
        )


@app.get("/")
async def viewer():
    return FileResponse("nimbus/viewer.html")


async def reserve(a, body, rid):
    owner = (*a.owner, body.session)
    async with app.state.pool.connection() as db, db.transaction():
        await db.execute("INSERT INTO dialogs VALUES(%s,%s,%s) ON CONFLICT DO NOTHING", owner)
        new = await one(
            db,
            """INSERT INTO requests(rid,run,uid,session,idem,payload,state,config)
          VALUES(%s,%s,%s,%s,%s,%s,'running',%s) ON CONFLICT DO NOTHING RETURNING rid""",
            (rid, *owner, body.idempotency_key, Jsonb(body.model_dump()), a.config),
        )
        if not new:
            old = await one(
                db,
                "SELECT * FROM requests WHERE run=%s AND uid=%s AND idem=%s",
                (*a.owner, body.idempotency_key),
            )
            if old and old["payload"] == body.model_dump() and old["state"] == "completed":
                return old
            raise HTTPException(409, "idempotency conflict or session busy")
        if isinstance(body, Confirm):
            await db.execute(
                """INSERT INTO confirmations SELECT run,uid,%s,id FROM proposals
                 WHERE run=%s AND uid=%s AND session=%s AND id=%s AND state IN ('pending','sent','sending')
                 ON CONFLICT DO NOTHING""",
                (body.idempotency_key, *owner, body.proposal_id),
            )
            prop = await one(
                db,
                """UPDATE proposals SET state=CASE WHEN state='sent' THEN state ELSE 'sending' END
               WHERE run=%s AND uid=%s AND session=%s AND id=%s AND state IN ('pending','sent','sending')
               AND id IN (SELECT proposal FROM confirmations WHERE run=%s AND uid=%s AND idem=%s)
               RETURNING content""",
                (*owner, body.proposal_id, *a.owner, body.idempotency_key),
            )
            if not prop:
                raise HTTPException(409, "proposal unavailable")
    return None


async def context(db, a, body, tr):
    async with db.transaction():
        await db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with tr.span("history") as s:
            rev = await revision(db, a)
            h = await rows(
                db,
                """SELECT question,answer FROM requests JOIN messages USING(rid)
                     WHERE run=%s AND uid=%s AND session=%s AND memory_revision=%s
                     ORDER BY created DESC LIMIT 6""",
                (*a.owner, body.session, rev),
            )
            history = []
            for item in h:
                if len(compact([item] + history)) > COMMON["history_chars"]:
                    break
                history.insert(0, item)
            s["count"] = len(history)
        with tr.span("memory") as s:
            memory = await recall(db, a, body.text, s)
        with tr.span("draft_lookup") as s:
            draft = await one(
                db,
                """SELECT id,content FROM proposals
                WHERE run=%s AND uid=%s AND session=%s AND state='pending'""",
                (*a.owner, body.session),
            )
            s["id"] = draft["id"] if draft else None
    return rev, history, memory, draft["content"] if draft else None


async def save_success(db, a, body, rid, result, rev):
    async with db.transaction():
        if isinstance(body, Confirm):
            await db.execute(
                "UPDATE proposals SET state='sent',ticket_id=%s WHERE id=%s",
                (result["ticket_id"], body.proposal_id),
            )
        else:
            if prop := result.get("proposal"):
                await db.execute(
                    """UPDATE proposals SET state='superseded'
                    WHERE run=%s AND uid=%s AND session=%s AND state IN ('pending','sending')""",
                    (*a.owner, body.session),
                )
                await db.execute(
                    "INSERT INTO proposals VALUES(%s,%s,%s,%s,%s,'pending',NULL)",
                    (prop["id"], *a.owner, body.session, Jsonb(prop["content"])),
                )
            await db.execute(
                "INSERT INTO messages VALUES(%s,%s,%s,%s)", (rid, body.text, result["text"], rev)
            )
        await db.execute(
            "UPDATE requests SET state='completed',result=%s WHERE rid=%s", (Jsonb(result), rid)
        )


def event(kind, data):
    return f"event: {kind}\ndata: {compact(data)}\n\n"


async def replay(old):
    yield event("start", dict(id=old["rid"], config=old["config"], replay=True))
    yield event("token", old["result"]["text"])
    yield event("done", old["result"])


async def stream(body, a, tr):
    rid = tr.data["id"]
    state, error, result = "failed", None, {}
    try:
        async with asyncio.timeout_at(
            asyncio.get_running_loop().time() + COMMON["deadline"] - tr.elapsed() / 1000
        ):
            yield event("start", dict(id=rid, config=a.config, replay=False))
            with tr.span("queue"):
                await app.state.limit.acquire()
            try:
                async with app.state.pool.connection() as db:
                    agent = Agent(a, tr, app.state.http, db)
                    rev = None
                    if isinstance(body, Confirm):
                        prop = await one(
                            db, "SELECT content FROM proposals WHERE id=%s", (body.proposal_id,)
                        )
                        ticket = await agent.tool(
                            Command(
                                name="create_ticket",
                                args=dict(**prop["content"], proposal_id=body.proposal_id),
                            ),
                            confirmed=True,
                        )
                        result = dict(
                            ticket_id=ticket["ticket_id"], text="Создано " + ticket["ticket_id"]
                        )
                        with tr.span("delivery"):
                            tr.data["ttft_ms"] = tr.elapsed()
                            yield event("token", result["text"])
                    else:
                        rev, h, mem, pending = await context(db, a, body, tr)
                        tokens = []
                        delivery = None
                        try:
                            async with aclosing(agent.answer(body.text, h, mem, pending)) as answer:
                                async for token in answer:
                                    if tr.data["ttft_ms"] is None and token.strip():
                                        tr.data["ttft_ms"] = tr.elapsed()
                                        delivery = dict(
                                            name="delivery",
                                            start_ms=tr.data["ttft_ms"],
                                            state="partial",
                                        )
                                        tr.spans.append(delivery)
                                    tokens.append(token)
                                    yield event("token", token)
                            if delivery:
                                delivery["state"] = "ok"
                        finally:
                            if delivery:
                                delivery.update(
                                    chunks=len(tokens),
                                    ms=round(tr.elapsed() - delivery["start_ms"], 3),
                                )
                        result = dict(text="".join(tokens), proposal=agent.proposal)
                    # Only a complete response reaches this short transaction.
                    with anyio.CancelScope(shield=True), tr.span("commit"):
                        await save_success(db, a, body, rid, result, rev)
                    tr.data["response"] = result
                    state = "completed"
            finally:
                app.state.limit.release()
    except (asyncio.CancelledError, GeneratorExit):
        state, error = "cancelled", "disconnect"
        raise
    except TimeoutError:
        error = "deadline_limit"
    except Stop as e:
        error = str(e)
    except psycopg.Error:
        error = "storage_unavailable"
    except Exception:
        logging.exception("request failed %s", rid)
        error = "internal"
    finally:
        with anyio.CancelScope(shield=True):
            async with app.state.pool.connection() as db:
                # A disconnect can race with the acknowledgement of COMMIT.
                if state != "completed":
                    saved = await one(db, "SELECT state,result FROM requests WHERE rid=%s", (rid,))
                    if saved and saved["state"] == "completed":
                        tr.data["late_event"] = error
                        state, error, result = "completed", None, saved["result"]
                        tr.data["response"] = result
                await db.execute(
                    """UPDATE requests SET state=%s,trace=%s WHERE rid=%s""",
                    (state, Jsonb(tr.finish(state, error)), rid),
                )
    yield event(
        "done" if state == "completed" else "error", result if not error else {"error": error}
    )


async def dispatch(body, a):
    start = time.perf_counter()
    rid = uuid4().hex
    try:
        async with asyncio.timeout(COMMON["deadline"]):
            old = await reserve(a, body, rid)
    except (TimeoutError, psycopg.Error) as e:
        raise HTTPException(503, "storage_unavailable") from e
    gen = replay(old) if old else stream(body, a, Trace(rid, a, start))
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/chat")
async def chat(body: Chat, a=Depends(actor)):
    return await dispatch(body, a)


@app.post("/confirm")
async def confirm(body: Confirm, a=Depends(actor)):
    return await dispatch(body, a)
