import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from .settings import CONFIGS, STATE, VERSIONS


def scrub(value):
    secrets = [
        os.getenv(name)
        for name in [
            "SERVICE_KEY",
            "LAB_KEY",
            "POSTGRES_PASSWORD",
            "LLM_KEY",
            *(i["user_id"].upper() for i in STATE["identities"]),
        ]
    ]

    def redact(v):
        if isinstance(v, dict):
            return {
                redact(k): "<hidden>"
                if re.fullmatch(
                    r"password|пароль|cvv|authorization|access_token|api[_-]?key|token", k, re.I
                )
                else redact(x)
                for k, x in v.items()
            }
        if isinstance(v, (list, tuple)):
            return [redact(x) for x in v]
        if not isinstance(v, str):
            return v
        for secret in secrets:
            if secret:
                v = v.replace(secret, "<hidden>")
        return re.sub(
            r"(?i)bearer\s+[\w.\-]+|sk-[\w-]{12,}|[\w.+-]+@[\w.-]+\.[a-z]+|"
            r"""["']?\b(?:пароль|password|cvv|access_token|api[_-]?key|токен|token)["']?\s*[:=]\s*"""
            r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,}]+)""",
            "<hidden>",
            v,
        )

    return redact(value)


class Trace:
    def __init__(self, rid, actor, start):
        self.start = start
        self.spans = []
        self.data = dict(
            id=rid,
            started=datetime.now(timezone.utc).isoformat(),
            config=actor.config,
            params=CONFIGS[actor.config],
            versions=VERSIONS,
            spans=self.spans,
            ttft_ms=None,
            retries=0,
            input=0,
            output=0,
            calls=0,
            cost=None,
            cost_reason="local model, no metered tariff",
        )

    def elapsed(self):
        return round((time.perf_counter() - self.start) * 1000, 3)

    @contextmanager
    def span(self, name, **details):
        item = dict(name=name, start_ms=self.elapsed(), state="ok", **details)
        self.spans.append(item)
        try:
            yield item
        except BaseException as e:
            item.update(state="error", error=type(e).__name__)
            raise
        finally:
            item["ms"] = round(self.elapsed() - item["start_ms"], 3)

    def finish(self, state, error=None):
        self.data.update(state=state, error=error, total_ms=self.elapsed())
        return scrub(self.data)
