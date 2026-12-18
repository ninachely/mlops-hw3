import json
import time
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from nimbus.agent import Agent, Stop, PROMPTS
from nimbus.client import identity
from nimbus.contracts import Command, Route
from nimbus.trace import Trace, scrub


def fake(content="Ответ", partial=False):
    data = {
        "choices": [{"delta": {"content": content}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 9},
    }
    text = "data: " + json.dumps(data) + "\n\n"
    if not partial:
        text += "data: [DONE]\n\n"
    return httpx.Response(200, text=text)


def agent(handler):
    a = identity("alice", "lab-" + uuid4().hex)
    return Agent(
        a,
        Trace(uuid4().hex, a, time.perf_counter()),
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        None,
    )


@pytest.mark.parametrize("error", [429, 500, 503, "timeout"])
async def test_retry(error):
    n = 0

    def reply(request):
        nonlocal n
        n += 1
        if n == 1:
            if error == "timeout":
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(error)
        return fake()

    g = agent(reply)
    assert [t async for t in g.generate("answer", {})] == ["Ответ"]
    assert g.trace.data["retries"] == 1 and n == 2


async def test_no_retry_partial():
    g = agent(lambda _: fake(partial=True))
    with pytest.raises(Stop, match="partial_stream"):
        async for part in g.generate("answer", {}):
            assert part == "Ответ"
    assert g.trace.data["calls"] == 1


@pytest.mark.parametrize(
    ("name", "args", "code"),
    [
        ("sql", {}, "unknown_tool"),
        ("get_account", {"tenant_id": "borealis"}, "bad_arguments"),
        ("get_ticket", {"ticket_id": "T100", "user_id": "alice"}, "bad_arguments"),
        ("get_service_status", {"service_id": "shell"}, "bad_arguments"),
        ("create_ticket", {}, "confirmation_required"),
    ],
)
async def test_bad_tool(name, args, code):
    g = agent(lambda _: pytest.fail("should not call HTTP"))
    with pytest.raises(Stop, match=code):
        await g.tool(Command(name=name, args=args))


async def test_http_and_limits():
    g = agent(lambda _: httpx.Response(503))
    cmd = Command(name="get_account", args={})
    with pytest.raises(Stop, match="http_tool_failed"):
        await g.tool(cmd)
    assert g.trace.data["retries"] == 1
    with pytest.raises(Stop, match="tool_limit"):
        await g.tool(cmd)
    with pytest.raises(Stop, match="input_limit"):
        await anext(g.generate("answer", {"x": "x" * 15000}))
    g.left = 0
    with pytest.raises(Stop, match="llm_limit"):
        await anext(g.generate("answer", {}))
    g.steps = g.cfg["steps"]
    with pytest.raises(Stop, match="step_limit"):
        g.step()


def test_no_secrets():
    token = identity("alice").headers["Authorization"]
    assert token.split()[1] not in json.dumps(scrub({"text": token}))
    with pytest.raises(ValidationError):
        Route.model_validate({"tenant_id": "x"})


async def test_misrouted_desk_response_is_not_logged():
    wrong = dict(
        tenant_id="wrong",
        name="private",
        plan="Plus",
        region="a",
        storage_used_gib=1,
        storage_limit_gib=10,
    )
    g = agent(lambda _: httpx.Response(200, json=wrong))
    with pytest.raises(Stop, match="scope_denied"):
        await g.tool(Command(name="get_account", args={}))
    assert "private" not in json.dumps(g.trace.spans)


async def test_budget_includes_retries():
    g = agent(lambda _: httpx.Response(429))
    g.input_left = len(PROMPTS["answer"].encode()) + 200
    with pytest.raises(Stop, match="input_limit"):
        await anext(g.generate("answer", {}))
    assert g.trace.data["calls"] == 1


def test_redaction_special_characters(monkeypatch):
    monkeypatch.setenv("LAB_KEY", 'a"b\\c')
    obj = scrub({"secret": 'a"b\\c', "token": "private", "text": 'CVV=555 password: "my phrase"'})
    assert obj == {"secret": "<hidden>", "token": "<hidden>", "text": "<hidden> <hidden>"}


async def test_wrong_region_rejected_before_trace():
    account = dict(
        tenant_id="aurora",
        name="a",
        plan="New",
        region="east",
        storage_used_gib=2,
        storage_limit_gib=12,
    )
    status = dict(
        service_id="search",
        region="west",
        status="outage",
        incident_id=None,
        description="RESERVED",
    )
    g = agent(
        lambda req: httpx.Response(
            200, json=account if req.url.path.endswith("get_account") else status
        )
    )
    await g.tool(Command(name="get_account", args={}))
    with pytest.raises(Stop, match="bad_tool_result"):
        await g.tool(Command(name="get_service_status", args={"service_id": "search"}))
    assert "RESERVED" not in json.dumps(g.trace.spans)


def test_redact_quoted_credentials():
    for value in [
        json.dumps({"api_key": 'two words "hidden-value"', "token": "hidden-value"}),
        "'password': 'two words hidden-value'",
        "TOKEN=hidden-value",
    ]:
        assert "hidden-value" not in scrub({"prompt": value})["prompt"]
