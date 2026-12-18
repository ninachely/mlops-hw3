import json
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from .settings import CONFIGS, STATE, VERSIONS


def scrub(value):
    text = json.dumps(value, ensure_ascii=False)
    for name in [
        "SERVICE_KEY",
        "LAB_KEY",
        "POSTGRES_PASSWORD",
        "LLM_KEY",
        *(i["user_id"].upper() for i in STATE["identities"]),
    ]:
        secret = os.getenv(name)
        if secret:
            text = text.replace(secret, "<hidden>")
    text = re.sub(r"(?i)bearer [\w.\-]+|sk-[\w-]{12,}|[\w.+-]+@[\w.-]+\.[a-z]+", "<hidden>", text)
    return json.loads(text)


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
