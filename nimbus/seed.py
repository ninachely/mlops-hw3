import asyncio
import json
import sys
from pathlib import Path

from psycopg.types.json import Jsonb

from .index import build, index_fact
from .settings import COMMON, STATE, checksum, pool, rows


async def rebuild_memory(db):
    await db.execute("LOCK TABLE facts IN SHARE MODE")
    await db.execute("DELETE FROM fact_index")
    for fact in await rows(db, "SELECT * FROM facts WHERE NOT deleted"):
        await index_fact(db, fact)


async def seed(path="data/knowledge.jsonl", memory=False):
    async with pool() as p, p.connection() as db, db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock(27180)")
        await db.execute(Path("nimbus/schema.sql").read_text())
        if memory:
            await rebuild_memory(db)
            return
        version = f"{checksum(path)}:{COMMON['embedding']}:{COMMON['chunk_chars']}"
        await build(db, [json.loads(s) for s in Path(path).read_text().splitlines()], version)
        for acc in STATE["accounts"]:
            await db.execute(
                """INSERT INTO desk.accounts VALUES(%s,%s)
              ON CONFLICT(tenant) DO UPDATE SET data=excluded.data""",
                (acc["tenant_id"], Jsonb(acc)),
            )
        for s in STATE["service_statuses"]:
            await db.execute(
                """INSERT INTO desk.statuses VALUES(%s,%s,%s)
              ON CONFLICT(service,region) DO UPDATE SET data=excluded.data""",
                (s["service_id"], s["region"], Jsonb(s)),
            )
        for t in STATE["tickets"]:
            await db.execute(
                """INSERT INTO desk.tickets VALUES('seed',%s,%s,%s,NULL,%s)
              ON CONFLICT(run,id) DO UPDATE SET data=excluded.data,uid=excluded.uid,tenant=excluded.tenant""",
                (t["ticket_id"], t["user_id"], t["tenant_id"], Jsonb(t)),
            )
        print("Index", version)


if __name__ == "__main__":
    asyncio.run(seed(memory="--memory" in sys.argv))
