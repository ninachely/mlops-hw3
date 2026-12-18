import json

import httpx

from nimbus.settings import API

r = httpx.get(API + "/health", timeout=8)
r.raise_for_status()
status = r.json()
print(json.dumps(status, indent=2))
assert status["active_chunks"] and status["pgvector"] and status["desk"]
assert "Трассы" in httpx.get(API + "/").text
print("API + viewer, pgvector and desk OK. LLM:", "OK" if status["llm"] else "unavailable")
