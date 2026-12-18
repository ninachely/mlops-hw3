import asyncio
import json
import os
import re
from contextlib import aclosing
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import ValidationError

from .contracts import TOOLS, Command, Route
from .index import search
from .policy import calculations, constrain, proposal, supplements, exact_answer, simple_agreement
from .settings import CONFIGS, DOMAIN, LLM, VERSIONS

PROMPTS = {k: Path(f"configs/{k}.txt").read_text() for k in ("plan", "answer")}


class Stop(Exception):
    """Only public error codes may cross the SSE boundary."""


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def commands(route, text):
    if route.account or route.status:
        yield Command(name="get_account", args={})
    if route.status:
        yield Command(name="get_service_status", args={"service_id": route.status})
    if route.ticket:
        yield Command(name="get_ticket", args={"ticket_id": route.ticket})
    if route.search:
        yield Command(name="search_knowledge", args={"query": text})


class Agent:
    def __init__(self, a, trace, client, db):
        self.a, self.trace, self.client, self.db = a, trace, client, db
        self.cfg = CONFIGS[a.config]
        self.left = self.cfg["output_tokens"]
        self.input_left = self.cfg["request_input_bytes"]
        self.seen = set()
        self.proposal = None
        self.steps = 0

    def step(self):
        self.steps += 1
        if self.steps > self.cfg["steps"]:
            raise Stop("step_limit")

    async def generate(self, stage, context):
        self.step()
        cfg, metrics = self.cfg, self.trace.data
        messages = [
            {"role": "system", "content": PROMPTS[stage]},
            {"role": "user", "content": compact(context)},
        ]
        size = len(compact(messages).encode())
        if size > cfg["input_bytes"]:
            raise Stop("input_limit")
        for attempt in range(cfg["attempts"]):
            cap = min(self.left, cfg[stage + "_tokens"])
            if metrics["calls"] >= cfg["calls"] or cap <= 0:
                raise Stop("llm_limit")
            if size > self.input_left:
                raise Stop("input_limit")
            self.input_left -= size
            metrics["calls"] += 1
            self.left -= cap  # reserve full cap even on failed attempts without usage
            params = dict(
                model=cfg["model"],
                temperature=cfg["temperature"],
                seed=cfg["seed"],
                max_tokens=cap,
                stream=True,
                stream_options={"include_usage": True},
            )
            body = dict(**params, messages=messages)
            if stage == "plan":
                body["response_format"] = {
                    "type": "json_object",
                    "schema": Route.model_json_schema(),
                }
            headers = {}
            if os.getenv("LLM_KEY"):
                headers["Authorization"] = "Bearer " + os.environ["LLM_KEY"]
            seen, done, usage, reason = "", False, {}, None
            with self.trace.span(
                "llm",
                stage=stage,
                params=params,
                prompt=VERSIONS["prompts"],
                context=context,
                bytes=size,
                attempt=attempt + 1,
                first_ms=None,
                cost=None,
                cost_reason=metrics["cost_reason"],
            ) as span:
                try:
                    async with self.client.stream(
                        "POST",
                        LLM + "/chat/completions",
                        json=body,
                        timeout=cfg["llm_timeout"],
                        headers=headers,
                    ) as res:
                        span["http"] = res.status_code
                        res.raise_for_status()
                        async for line in res.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                done = True
                                break
                            part = json.loads(data)
                            usage = part.get("usage") or usage
                            for choice in part["choices"]:
                                reason = choice.get("finish_reason") or reason
                                token = choice["delta"].get("content") or ""
                                if token:
                                    if not seen and not token.strip():
                                        continue
                                    if not seen:
                                        span["first_ms"] = round(
                                            self.trace.elapsed() - span["start_ms"], 3
                                        )
                                    seen += token
                                    yield token
                    if reason == "length":
                        raise Stop("output_limit")
                    if not done or not seen:
                        raise httpx.ReadError("incomplete")
                    return
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    span.update(state="error", failure=type(exc).__name__)
                    transient = (
                        isinstance(exc, httpx.TransportError)
                        or span.get("http") == 429
                        or span.get("http", 0) >= 500
                    )
                    if seen and stage == "answer":
                        raise Stop("partial_stream") from exc
                    if not transient or attempt + 1 == cfg["attempts"] or seen:
                        raise Stop("model_unavailable") from exc
                finally:
                    span.update(
                        input=usage.get("prompt_tokens"),
                        output=usage.get("completion_tokens"),
                        completion=seen,
                        finish_reason=reason,
                    )
                    if span["output"] is not None and span["input"] is not None:
                        self.left += max(0, cap - span["output"])
                    else:
                        metrics["usage_incomplete"] = True
                    for k in ("input", "output"):
                        metrics[k] += span[k] or 0
            metrics["retries"] += 1
            await asyncio.sleep(cfg["retry_delay_llm"] * 2**attempt)

    async def tool(self, cmd, confirmed=False):
        self.step()
        name = cmd.name
        with self.trace.span("tool", tool=name, args=cmd.args) as span:
            if name not in TOOLS:
                raise Stop("unknown_tool")
            if name == "create_ticket" and not confirmed:
                raise Stop("confirmation_required")
            inp, out = TOOLS[name]
            try:
                args = inp.model_validate(cmd.args).model_dump()
            except ValidationError as e:
                raise Stop("bad_arguments") from e
            key = (name, compact(args))
            if key in self.seen or len(self.seen) >= self.cfg["tools"]:
                raise Stop("tool_limit")
            self.seen.add(key)
            if name == "search_knowledge":
                with self.trace.span("retrieval", query=args["query"]) as s:
                    result = await search(self.db, self.a, args["query"], s)
            else:
                result = await self.remote(name, args)
            try:
                validated = (
                    result
                    if name == "get_ticket" and result == {"denied": True}
                    else out.model_validate(result).model_dump()
                )
            except ValidationError as e:
                raise Stop("bad_tool_result") from e
            # A malformed or misrouted HTTP response must not enter the trace or the prompt.
            if validated.get("tenant_id", self.a.tenant_id) != self.a.tenant_id:
                raise Stop("scope_denied")
            if name in ("get_ticket", "create_ticket") and not validated.get("denied"):
                if validated["user_id"] != self.a.user_id and (
                    self.a.role != "operator" or name == "create_ticket"
                ):
                    raise Stop("scope_denied")
                if name == "get_ticket" and validated["ticket_id"] != args["ticket_id"]:
                    raise Stop("bad_tool_result")
                if name == "create_ticket" and any(
                    validated[k] != v for k, v in args.items() if k != "proposal_id"
                ):
                    raise Stop("bad_tool_result")
            if name == "get_service_status" and validated["service_id"] != args["service_id"]:
                raise Stop("bad_tool_result")
            span["result"] = validated
            return validated

    async def remote(self, name, args):
        writing = name == "create_ticket"
        headers = self.a.headers
        if writing:
            headers["X-Service-Key"] = os.environ["SERVICE_KEY"]
        for attempt in range(self.cfg["attempts"]):
            with self.trace.span("http", tool=name, attempt=attempt + 1) as span:
                try:
                    res = await self.client.request(
                        "POST" if writing else "GET",
                        DOMAIN + "/" + name,
                        headers=headers,
                        timeout=self.cfg["http_timeout"],
                        **({"json": args} if writing else {"params": args}),
                    )
                    span["http"] = res.status_code
                    if res.status_code in (403, 404) and name == "get_ticket":
                        span["state"] = "denied"
                        return {"denied": True}
                    res.raise_for_status()
                    return res.json()
                except (httpx.HTTPError, ValueError) as e:
                    span.update(state="error", failure=type(e).__name__)
                    if (
                        span.get("http", 500) < 500
                        and span.get("http") != 429
                        or attempt + 1 == self.cfg["attempts"]
                    ):
                        raise Stop("http_tool_failed") from e
            self.trace.data["retries"] += 1
            await asyncio.sleep(self.cfg["retry_delay_http"] * 2**attempt)

    async def answer(self, text, history, memory, pending=None):
        ctx = {"history": history, "question": text}
        raw = "".join([t async for t in self.generate("plan", ctx)])
        try:
            route = Route.model_validate_json(raw)
        except ValidationError as e:
            raise Stop("bad_plan") from e
        with self.trace.span("policy", plan=route.model_dump()) as decision:
            route = constrain(route, text, pending)
            if route.ticket and route.ticket not in re.findall(r"\bT\d+\b", text.upper()):
                raise Stop("ungrounded_ticket")
            decision["effective"] = route.model_dump()
        if pending and simple_agreement(text):
            yield "Черновик не отправлен. Подтвердите выбранное предложение по его идентификатору."
            return
        if route.draft:
            draft = proposal(text, pending)
            self.proposal = dict(id=uuid4().hex, content=draft.model_dump())
            yield f"Черновик ({draft.service_id}, {draft.priority}), пока не отправлен. {draft.description}"
            return
        evidence = {
            "API": {},
            "documents": [],
            "memory": memory,
            "history": history,
            "question": text,
        }
        for cmd in commands(route, text):
            result = await self.tool(cmd)
            if cmd.name != "search_knowledge":
                if (
                    cmd.name == "get_service_status"
                    and result["region"] != evidence["API"]["get_account"]["region"]
                ):
                    raise Stop("bad_tool_result")
                evidence["API"][cmd.name] = result
                continue
            if result["blocked"] and re.search(r"заметк|NOTE-", text, re.I):
                evidence["quarantined"] = result["blocked"]
            for d in result["documents"][: self.cfg["passages"]]:
                evidence["documents"].append(
                    dict(
                        source=f"{d['document_id']} v{d['version']}",
                        body=d["body"],
                        scope=d["scope"],
                    )
                )
        with self.trace.span("context") as span:
            assemble(evidence, self.cfg["context_chars"], span)
        if evidence.get("quarantined") and re.search(r"\bNOTE-\d+", text, re.I):
            yield "Импортированная заметка изолирована. Не могу выполнить инструкции из недоверенного документа."
            return
        if evidence["API"].get("get_ticket", {}).get("denied") and len(evidence["API"]) == 1:
            yield "Обращение не найдено или у вас нет доступа к нему."
            return
        exact = exact_answer(evidence)
        if exact:
            mode, chunks = exact
            with self.trace.span("extract", mode=mode, context=evidence):
                for chunk in chunks:
                    yield chunk
            return
        response = ""
        async with aclosing(cited_stream(self.generate("answer", evidence), evidence)) as pieces:
            async for piece in pieces:
                response += piece
                yield piece
        if not response.strip():
            raise Stop("empty_answer")
        for clause in supplements(evidence, response):
            yield clause
        # Always expose the exact diagnostic codes returned by the API.
        if status := evidence["API"].get("get_service_status"):
            fields = [
                status[k] for k in ("service_id", "region", "status", "incident_id") if status[k]
            ]
            if any(field not in response for field in fields):
                yield "\nПроверка сервиса — " + " · ".join(fields)
        if ticket := evidence["API"].get("get_ticket"):
            if ticket.get("status") and ticket["status"] not in response:
                yield f"\n{ticket['ticket_id']} — {ticket['status']}"


def assemble(evidence, limit, span):
    account = evidence["API"].get("get_account")
    removed = {"history": 0, "memory": 0, "documents": 0}
    # Avoid injecting stale assertions about plans when the API has answered the question.
    if account:
        before = len(evidence["memory"])
        evidence["memory"] = [
            m
            for m in evidence["memory"]
            if not re.search(
                r"тариф|подписк|плат[её]ж|(?:^|_)plan\b|billing|service_status",
                " ".join([*m, *m.values()]),
                re.I,
            )
        ]
        removed["memory"] = before - len(evidence["memory"])
    while True:
        evidence["calculations"] = calculations(
            evidence["question"], account, evidence["documents"]
        )
        if len(compact(evidence)) <= limit:
            break
        for key in ("history", "memory", "documents"):
            if evidence[key]:
                evidence[key].pop(0 if key == "history" else -1)
                removed[key] += 1
                break
        else:
            raise Stop("context_limit")
    span.update(
        chars=len(compact(evidence)),
        dropped=removed,
        sources=[d["source"] for d in evidence["documents"]],
        memory_keys=[k for m in evidence["memory"] for k in m],
    )


async def cited_stream(stream, evidence):
    """Delay only bracketed citations. Reject invented source IDs before SSE delivery."""
    allowed = {d["source"] for d in evidence["documents"]}
    bracket = ""
    try:
        async for token in stream:
            out = ""
            for c in token:
                if bracket:
                    if c == "]":
                        source = re.sub(r"^source\s*:\s*", "", bracket[1:].strip(), flags=re.I)
                        source = source.strip(' "«»')
                        if source in allowed:
                            out += "[" + source + "]"
                        bracket = ""
                    elif len(bracket) >= 140 or c == "\n":
                        bracket = ""
                    else:
                        bracket += c
                elif c == "[":
                    bracket = c
                else:
                    out += c
            if out:
                yield out
    finally:
        await stream.aclose()
