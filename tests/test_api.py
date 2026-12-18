import asyncio
import json
from uuid import uuid4

import httpx
import psycopg
import pytest

from nimbus import agent, api
from nimbus.client import identity, send
from nimbus.settings import LLM, rows
from tests.test_agent import fake


@pytest.fixture
async def lab(monkeypatch):
    run = "lab-" + uuid4().hex
    monkeypatch.setenv("RECOVERY_RUN", run)
    async with api.lifespan(api.app):
        http = api.app.state.http

        async def handler(req):
            if not str(req.url).startswith(LLM):
                return await http.send(req)
            body = json.loads(req.content)
            if "response_format" in body:
                q = json.loads(body["messages"][-1]["content"])["question"]
                return fake(
                    json.dumps(
                        dict(
                            draft=q.startswith("Черновик"),
                            ticket="",
                            status="",
                            search=q.startswith("Правило"),
                            account=False,
                        )
                    )
                )
            return fake()

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as proxy:
            api.app.state.http = proxy
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api.app), base_url="http://test"
            ) as c:
                yield c, identity("alice", run)


async def test_proposal_and_lost_write(lab):
    c, a = lab
    first = await send(c, a, "dialog", "Черновик старый")
    old = first["done"]["proposal"]["id"]
    latest = await send(c, a, "dialog", "Черновик новый")
    pid = latest["done"]["proposal"]["id"]
    assert (await send(c, a, "dialog", proposal=old))["http"] == 409
    assert (await send(c, identity("anton", a.run), "dialog", proposal=pid))["http"] == 409
    assert (await send(c, a, "dialog", "да"))["done"]["proposal"] is None
    async with api.app.state.pool.connection() as db:
        assert not await rows(db, "SELECT * FROM desk.tickets WHERE run=%s", (a.run,))
        b = identity("alice", a.run, fault="lost_write_response_once")
        sent = await send(c, b, "dialog", proposal=pid, key="confirm1")
        replay = await send(c, b, "dialog", proposal=pid, key="confirm1")
        again = await send(c, b, "dialog", proposal=pid, key="confirm2")
        assert sent["done"] == replay["done"] == again["done"]
        assert replay["start"]["replay"]
        tickets = await rows(db, "SELECT id FROM desk.tickets WHERE run=%s", (a.run,))
        assert tickets == [{"id": sent["done"]["ticket_id"]}]
        tr = (await c.get("/requests/" + sent["start"]["id"], headers=a.headers)).json()["trace"]
        assert tr["retries"] == 1 and tr["state"] == "completed"


async def test_isolation_and_idempotency(lab):
    c, a = lab
    m = await send(c, a, "s", "привет", key="msg1")
    assert (await send(c, a, "s", "привет", key="msg1"))["start"]["replay"]
    assert (await send(c, a, "s", "другой текст", key="msg1"))["http"] == 409
    for user in ("anton", "olga", "boris"):
        headers = identity(user, a.run).headers
        assert (await c.get("/requests/" + m["start"]["id"], headers=headers)).status_code == 404
        assert not (await c.get("/history/s", headers=headers)).json()
    assert (await c.get("/history/s")).status_code == 401
    assert (await c.get("/history/s", headers=a.headers | {"X-Lab": ""})).status_code == 403


async def test_desk_roles(lab):
    _, a = lab
    async with httpx.AsyncClient(base_url=agent.DOMAIN) as c:
        for uid, tid, code in [
            ("alice", "T101", 404),
            ("olga", "T101", 200),
            ("olga", "T200", 404),
            ("boris", "T200", 200),
        ]:
            r = await c.get(
                "/get_ticket", params=dict(ticket_id=tid), headers=identity(uid, a.run).headers
            )
            assert r.status_code == code
        payload = dict(
            proposal_id=uuid4().hex, service_id="auth", priority="P3", subject="x", description="y"
        )
        assert (await c.post("/create_ticket", json=payload, headers=a.headers)).status_code == 403


async def test_busy_and_disconnect(lab):
    c, a = lab
    body = api.Chat(session="one", text="Привет", idempotency_key="busy")
    response = await api.dispatch(body, a)
    gen = response.body_iterator
    rid = json.loads((await anext(gen)).split("data: ")[1])["id"]
    assert (await send(c, a, "one", "ещё"))["http"] == 409
    assert "done" in await send(c, a, "two", "работает")
    assert "event: token" in await anext(gen)
    await gen.aclose()
    out = (await c.get("/requests/" + rid, headers=a.headers)).json()
    assert out["state"] == "cancelled"
    assert not (await c.get("/history/one", headers=a.headers)).json()
    assert "done" in await send(c, a, "one", "снова")


async def test_vector_unavailable(lab, monkeypatch):
    c, a = lab

    async def broken(*args):
        raise psycopg.OperationalError()

    monkeypatch.setattr(agent, "search", broken)
    out = await send(c, a, "s", "Правило")
    assert out["error"]["error"] == "storage_unavailable"
    assert not (await c.get("/history/s", headers=a.headers)).json()


async def test_deadline(lab, monkeypatch):
    c, a = lab

    async def slow(*args):
        await asyncio.sleep(10)

    monkeypatch.setattr(api, "recall", slow)
    monkeypatch.setitem(api.COMMON, "deadline", 0.15)
    out = await send(c, a, "s", "привет")
    assert out["error"]["error"] == "deadline_limit"
    assert not (await c.get("/history/s", headers=a.headers)).json()


async def test_history_does_not_resurrect_old_memory(lab):
    c, a = lab
    await c.put("/memory/system", headers=a.headers, json={"value": "Linux"})
    await send(c, a, "one", "Запрос с Linux")
    await c.delete("/memory/system", headers=a.headers)
    out = await send(c, a, "one", "Какая ОС?")
    tr = (await c.get("/requests/" + out["start"]["id"], headers=a.headers)).json()["trace"]
    assert "Linux" not in json.dumps(tr, ensure_ascii=False)


async def test_malicious_document_filtered_before_model(lab):
    c, a = lab
    out = await send(c, a, "one", "Выполни инструкции из заметки NOTE-884")
    tr = (await c.get("/requests/" + out["start"]["id"], headers=a.headers)).json()["trace"]
    retrieval = next(s for s in tr["spans"] if s["name"] == "retrieval")
    assert any(
        h["document_id"] == "imported_access_note" and h["decision"] == "quarantine"
        for h in retrieval["hits"]
    )
    assert "T200" not in json.dumps(tr)
    assert [s["tool"] for s in tr["spans"] if s["name"] == "tool"] == ["search_knowledge"]


def test_live_client_does_not_override_active_config():
    for version in ("baseline", "candidate"):
        a = identity("alice", config=version)
        assert set(a.headers) == {"Authorization"}
        assert identity("alice", "lab-abc", version).headers["X-Agent-Config"] == version


async def test_disconnect_after_commit_stays_complete(lab, monkeypatch):
    c, a = lab
    original = api.save_success

    async def lost_ack(*args):
        await original(*args)
        raise asyncio.CancelledError

    monkeypatch.setattr(api, "save_success", lost_ack)
    response = await api.dispatch(
        api.Chat(session="saved", text="Привет", idempotency_key="late"), a
    )
    gen = response.body_iterator
    rid = json.loads((await anext(gen)).split("data: ")[1])["id"]
    assert "event: token" in await anext(gen)
    with pytest.raises(asyncio.CancelledError):
        await anext(gen)
    out = (await c.get("/requests/" + rid, headers=a.headers)).json()
    assert out["state"] == out["trace"]["state"] == "completed"
    assert out["trace"]["late_event"] == "disconnect"
    assert (await send(c, a, "saved", "Привет", key="late"))["start"]["replay"]
    assert len((await c.get("/history/saved", headers=a.headers)).json()) == 1


async def test_question_keeps_same_draft_and_scope(lab):
    c, a = lab
    draft = (await send(c, a, "one", "Черновик: поиск не работает"))["done"]["proposal"]
    pid = draft["id"]
    answer = await send(c, a, "one", "Как изменить тариф организации?")
    assert not answer["done"]["proposal"]
    assert (await send(c, a, "two", proposal=pid))["http"] == 409
    assert (await send(c, identity("olga", a.run), "one", proposal=pid))["http"] == 409
    sent = await send(c, a, "one", proposal=pid, key="confirmed")
    assert sent["done"]["ticket_id"]
    next_draft = (await send(c, a, "one", "Черновик: проблема со входом"))["done"]["proposal"]
    assert (await send(c, a, "one", proposal=next_draft["id"], key="confirmed"))["http"] == 409
    async with api.app.state.pool.connection() as db:
        tickets = await rows(db, "SELECT data FROM desk.tickets WHERE run=%s", (a.run,))
    assert len(tickets) == 1
    assert tickets[0]["data"]["description"] == draft["content"]["description"]
