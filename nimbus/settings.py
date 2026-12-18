import hashlib
import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from secrets import compare_digest

from dotenv import load_dotenv
from fastapi import Header, HTTPException
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

load_dotenv(".env")
ROOT = Path(".")
PG = os.getenv("DATABASE_URL", f"dbname=postgres user=postgres host={Path('.local/pg').resolve()}")
DOMAIN = os.getenv("DOMAIN_URL", "http://127.0.0.1:8181")
API = os.getenv("AGENT_URL", "http://127.0.0.1:8180")
LLM = os.getenv("LLM_URL", "http://127.0.0.1:8182/v1")
ACTIVE = os.getenv("AGENT_CONFIG", "baseline")
STATE = json.loads(Path("data/service_state.json").read_text())
COMMON = tomllib.loads(Path("configs/common.toml").read_text())
CONFIGS = {
    name: COMMON | tomllib.loads(Path(f"configs/{name}.toml").read_text())
    for name in ("baseline", "candidate")
}


def checksum(*paths):
    h = hashlib.sha256()
    for path in sorted(paths, key=str):
        h.update(Path(path).read_bytes())
    return h.hexdigest()[:16]


VERSIONS = {
    "code": checksum(*Path("nimbus").glob("*.py"), "nimbus/schema.sql"),
    "prompts": checksum(*Path("configs").glob("*.txt")),
    "configs": checksum(*Path("configs").glob("*.toml")),
    "tools": checksum("nimbus/contracts.py"),
    "protocol": checksum(
        "scripts/bench.py", "scripts/gate.py", "scripts/rubric.py", "scripts/score.py"
    ),
    "weights": checksum("scripts/models.py"),
    "dependencies": checksum("uv.lock"),
    "state": checksum("data/service_state.json"),
    "corpus": checksum("data/knowledge.jsonl"),
}


def pool():
    return AsyncConnectionPool(
        PG,
        open=False,
        min_size=1,
        max_size=16,
        timeout=4,
        kwargs={"row_factory": dict_row, "autocommit": True},
    )


@dataclass(frozen=True)
class Actor:
    user_id: str
    tenant_id: str
    role: str
    run: str = "live"
    config: str = ACTIVE
    fault: str = ""

    @property
    def owner(self):
        return (self.run, self.user_id)

    @property
    def headers(self):
        # The live API owns the active config. A CLI or desk process may have a different default.
        if self.run == "live":
            return {"Authorization": "Bearer " + os.environ[self.user_id.upper()]}
        return {
            "Authorization": "Bearer " + os.environ[self.user_id.upper()],
            "X-Run": self.run,
            "X-Agent-Config": self.config,
            "X-Fault": self.fault,
            "X-Lab": os.environ["LAB_KEY"],
        }


def actor(
    authorization: str = Header(""),
    x_run: str = Header("live", pattern=r"^[\w-]{1,80}$"),
    x_lab: str = Header(""),
    x_agent_config: str = Header(ACTIVE),
    x_fault: str = Header(""),
):
    if x_run != "live" or x_fault or x_agent_config != ACTIVE:
        if (
            x_run == "live"
            or not x_run.startswith("lab-")
            or not x_lab
            or not compare_digest(x_lab, os.environ["LAB_KEY"])
            or x_agent_config not in CONFIGS
        ):
            raise HTTPException(403, "lab only")
    for row in STATE["identities"]:
        key = os.environ.get(row["user_id"].upper())
        if key and compare_digest(authorization, "Bearer " + key):
            return Actor(**row, run=x_run, config=x_agent_config, fault=x_fault)
    raise HTTPException(401, "bad token")


async def one(db, sql, args=()):
    return await (await db.execute(sql, args)).fetchone()


async def rows(db, sql, args=()):
    return await (await db.execute(sql, args)).fetchall()
