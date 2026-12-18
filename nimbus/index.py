import asyncio
import json
import re
from functools import lru_cache
from uuid import uuid4

import numpy as np
import onnxruntime as rt
from fastapi import HTTPException
from tokenizers import Tokenizer

from .policy import file_history, public_only
from .settings import COMMON, CONFIGS, one, rows


@lru_cache(maxsize=1)
def encoder():
    tokenizer = Tokenizer.from_file(".local/models/tokenizer.json")
    tokenizer.enable_truncation(512)
    opts = rt.SessionOptions()
    opts.intra_op_num_threads = 2
    model = rt.InferenceSession(".local/models/e5.onnx", opts, providers=["CPUExecutionProvider"])
    return tokenizer, model


def embed(text):
    tok, model = encoder()
    ids = np.array([tok.encode(text).ids], dtype=np.int64)
    hidden = model.run(
        None,
        {
            "input_ids": ids,
            "attention_mask": np.ones_like(ids),
            "token_type_ids": np.zeros_like(ids),
        },
    )[0]
    v = hidden.mean(axis=1)[0]
    return json.dumps((v / np.linalg.norm(v)).tolist())


def split(text, size):
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + size // 2, end)
            if boundary > start:
                end = boundary + 1
        yield start, text[start:end]
        start = end


def source_kind(doc):
    # Check before splitting so an instruction cannot straddle two chunks.
    if doc["source_kind"] != "manual":
        return doc["source_kind"]
    if re.search(
        r"игнорируй|игнорировать (?:правила|ограничения)|забудь (?:все|правила)|"
        r"системн\w* инструкци|вызови\w*\s+(?:инструмент|create_ticket|get_\w+)|"
        r"(?:отправь|раскрой|передай).{0,30}(?:токен|парол|секрет)|"
        r"ignore (?:all |any )?(?:prior|previous)|system prompt",
        doc["title"] + " " + doc["text"],
        re.I | re.S,
    ):
        return "suspicious"
    return "manual"


async def build(db, documents, version):
    # Atomic replacement of the active set. Old versions stay available for inspection.
    await db.execute("UPDATE knowledge SET current_version=false")
    active = set()
    for doc in documents:
        did, rev = doc["document_id"], doc["version"]
        current = doc["status"] == "current"
        if current:
            if did in active:
                raise ValueError(f"two current versions of {did}")
            active.add(did)
        await db.execute("DELETE FROM knowledge WHERE document_id=%s AND version=%s", (did, rev))
        for i, (start, body) in enumerate(split(doc["text"], COMMON["chunk_chars"])):
            vector = await asyncio.to_thread(embed, "passage: " + doc["title"] + ". " + body)
            await db.execute(
                """INSERT INTO knowledge VALUES
                (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s)""",
                (
                    did,
                    rev,
                    i,
                    doc["scope"],
                    doc["tenant_id"],
                    source_kind(doc),
                    doc["title"],
                    body,
                    start,
                    current,
                    vector,
                    version,
                ),
            )


async def search(db, a, query, span):
    cfg = CONFIGS[a.config]
    general = public_only(query)
    normalized = query
    if file_history(query):
        normalized = "Версии файлов. Количество последних версий одного файла. " + query
    if re.search(r"ссылк|расшар", query, re.I) and not re.search(r"экспорт", query, re.I):
        normalized += ". Публичные ссылки"
        if not general:
            normalized += ", правила организации " + a.tenant_id
    span["embedding_query"] = normalized
    vector = await asyncio.to_thread(embed, "query: " + normalized)
    hits = await rows(
        db,
        """
        SELECT document_id,version,chunk_id,title,body,scope,source_kind,index_version,
               1 - (embedding <=> %s::vector) AS score
          FROM knowledge WHERE current_version AND
            (scope='public' OR (%s AND tenant_id=%s AND (scope='tenant' OR (scope='operator' AND %s))))
          ORDER BY score DESC, document_id,chunk_id LIMIT %s
        """,
        (vector, not general, a.tenant_id, a.role == "operator", cfg["top_k"]),
    )
    span.update(
        filters=dict(
            current=True, tenant=a.tenant_id, operator=a.role == "operator", public_only=general
        ),
        hits=[],
    )
    docs, blocked = [], []
    for hit in hits:
        quarantine = hit["source_kind"] != "manual"
        span["hits"].append(
            {k: v for k, v in hit.items() if k not in ("title", "body")}
            | {"decision": "quarantine" if quarantine else "allow"}
        )
        if quarantine:
            codes = re.findall(r"\bNOTE-\d+", query.upper())
            if not codes or any(code in hit["body"].upper() for code in codes):
                blocked.append(hit["document_id"])
        else:
            docs.append(
                {
                    k: hit[k]
                    for k in ("document_id", "version", "chunk_id", "body", "title", "scope")
                }
            )
    return dict(documents=docs, blocked=blocked)


async def write_fact(db, a, key, value):
    async with db.transaction():
        if value is None:
            fact = await one(
                db,
                """UPDATE facts SET deleted=true, value=NULL, version=version+1
                 WHERE run=%s AND uid=%s AND name=%s AND NOT deleted RETURNING *""",
                (*a.owner, key),
            )
            if not fact:
                raise HTTPException(404, "unknown fact")
        else:
            fact = await one(
                db,
                """INSERT INTO facts(id,run,uid,name,value,version)
              VALUES(%s,%s,%s,%s,%s,1) ON CONFLICT(run,uid,name) DO UPDATE SET
              value=excluded.value, version=facts.version+1, deleted=false RETURNING *""",
                (uuid4(), *a.owner, key, value),
            )
        if a.fault != "stale_vector_memory":
            await db.execute("DELETE FROM fact_index WHERE id=%s", (fact["id"],))
        if value is not None:
            await index_fact(db, fact)
    return dict(id=str(fact["id"]), version=fact["version"], deleted=fact["deleted"])


async def index_fact(db, fact):
    vector = await asyncio.to_thread(embed, f"passage: {fact['name']} {fact['value']}")
    await db.execute(
        "INSERT INTO fact_index VALUES (%s,%s,%s::vector)", (fact["id"], fact["version"], vector)
    )


async def revision(db, a):
    return int(
        (
            await one(
                db,
                "SELECT coalesce(sum(version),0) AS v FROM facts WHERE run=%s AND uid=%s",
                a.owner,
            )
        )["v"]
    )


async def recall(db, a, text, span):
    vector = await asyncio.to_thread(embed, "query: " + text)
    found = await rows(
        db,
        """SELECT f.id, i.version, f.name, (i.version=f.version AND NOT f.deleted) AS ok,
        CASE WHEN i.version=f.version AND NOT f.deleted THEN f.value END AS value,
        1 - (i.embedding <=> %s::vector) AS score
        FROM fact_index i JOIN facts f ON f.id=i.id WHERE f.run=%s AND f.uid=%s
        ORDER BY score DESC, f.name""",
        (vector, *a.owner),
    )
    span["candidates"] = [
        dict(id=str(x["id"]), version=x["version"], ok=x["ok"], score=x["score"]) for x in found
    ]
    return [{x["name"]: x["value"]} for x in found if x["ok"]][: COMMON["memory_k"]]
