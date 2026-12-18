"""Exercise the actual seed operation twice on an initialized homework instance."""

import asyncio
import os
from uuid import uuid4

import httpx

from nimbus.client import identity
from nimbus.seed import seed
from nimbus.settings import DOMAIN, one, pool


async def verify():
    a = identity("alice", "lab-" + uuid4().hex)
    pid = uuid4().hex
    payload = dict(
        service_id="search",
        subject="Повтор seed",
        description="Проверка сохранности",
        priority="P3",
        proposal_id=pid,
    )
    headers = a.headers | {"X-Service-Key": os.environ["SERVICE_KEY"]}
    async with httpx.AsyncClient(base_url=DOMAIN) as client, pool() as p:
        saved = await client.post("/create_ticket", json=payload, headers=headers)
        saved.raise_for_status()
        original = saved.json()

        async def counts():
            async with p.connection() as db:
                return await one(
                    db,
                    """SELECT
                    (SELECT count(*) FROM knowledge WHERE current_version) AS active,
                    (SELECT count(*) FROM desk.tickets WHERE run='seed') AS initial_tickets,
                    (SELECT count(*) FROM desk.tickets WHERE run=%s) AS created""",
                    (a.run,),
                )

        before = await counts()
        assert before["created"] == 1
        print("before", before, original["ticket_id"])
        for i in range(2):
            await seed()
            after = await counts()
            assert after == before
            found = await client.get(
                "/get_ticket", params={"ticket_id": original["ticket_id"]}, headers=a.headers
            )
            found.raise_for_status()
            assert found.json() == original
            print("after", i + 1, after, found.json()["ticket_id"])


if __name__ == "__main__":
    asyncio.run(verify())
