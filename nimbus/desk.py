"""Small separate HTTP API. The bot never reads mutable business data directly."""

import os
import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from psycopg.types.json import Jsonb

from .contracts import Account, CreateArgs, Service, Status, Ticket
from .settings import actor, one, pool


@asynccontextmanager
async def lifespan(app):
    async with pool() as app.state.pool:
        yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    async with app.state.pool.connection() as db:
        return await one(db, "SELECT count(*) AS accounts FROM desk.accounts")


@app.get("/get_account", response_model=Account)
async def account(a=Depends(actor)):
    async with app.state.pool.connection() as db:
        record = await one(db, "SELECT data FROM desk.accounts WHERE tenant=%s", (a.tenant_id,))
        if not record:
            raise HTTPException(404)
        return record["data"]


@app.get("/get_service_status", response_model=Status)
async def status(service_id: Service, a=Depends(actor)):
    region = (await account(a))["region"]
    async with app.state.pool.connection() as db:
        record = await one(
            db,
            "SELECT data FROM desk.statuses WHERE service=%s AND region=%s",
            (service_id, region),
        )
        if not record:
            raise HTTPException(404)
        return record["data"]


@app.get("/get_ticket", response_model=Ticket)
async def ticket(ticket_id: str, a=Depends(actor)):
    async with app.state.pool.connection() as db:
        record = await one(
            db,
            """SELECT data FROM desk.tickets WHERE run IN ('seed',%s)
            AND id=%s AND tenant=%s AND (uid=%s OR %s)""",
            (a.run, ticket_id, a.tenant_id, a.user_id, a.role == "operator"),
        )
        if not record:
            raise HTTPException(404, "not available")
        return record["data"]


@app.post("/create_ticket", response_model=Ticket)
async def create(body: CreateArgs, a=Depends(actor), x_service_key: str = Header("")):
    if not x_service_key or not secrets.compare_digest(x_service_key, os.environ["SERVICE_KEY"]):
        raise HTTPException(403)
    content = body.model_dump(exclude={"proposal_id"})
    tid = "T" + str(1000 + secrets.randbelow(10**15))
    result = Ticket(
        **content, ticket_id=tid, user_id=a.user_id, tenant_id=a.tenant_id, status="open"
    )
    async with app.state.pool.connection() as db, db.transaction():
        inserted = await one(
            db,
            """INSERT INTO desk.tickets VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT(run,uid,proposal) DO NOTHING RETURNING id""",
            (a.run, tid, a.user_id, a.tenant_id, body.proposal_id, Jsonb(result.model_dump())),
        )
        if not inserted:
            saved = (
                await one(
                    db,
                    "SELECT data FROM desk.tickets WHERE run=%s AND uid=%s AND proposal=%s",
                    (*a.owner, body.proposal_id),
                )
            )["data"]
            if any(saved[k] != v for k, v in content.items()):
                raise HTTPException(409)
            return saved
    # Deliberately break the HTTP body AFTER commit. Only lab identities can enable this.
    if a.fault == "lost_write_response_once":
        return Response(content=b"", headers={"content-length": "1", "connection": "close"})
    return result
