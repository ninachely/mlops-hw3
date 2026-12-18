import pytest

from nimbus.agent import assemble, compact, Stop
from nimbus.policy import calculations, constrain, proposal
from nimbus.contracts import Route


def test_new_data():
    account = dict(storage_limit_gib=121, storage_used_gib=47, plan="Pro")
    docs = [dict(source="trash v8", body="Корзина. Basic — 8 дней, Pro — 43 дня.")]
    assert calculations("Остаток места на диске?", account, []) == {"free_gib": 74}
    comparison = calculations("Файл удалён 41 день назад", account, docs)["retention"]
    assert comparison["days_left"] == 2 and not comparison["expired"]
    assert calculations("Удалён 47 дней назад", account, docs)["retention"]["expired"]


def test_reworded_questions_and_edits():
    empty = Route(account=False, status="", ticket="", search=False, draft=False)
    for q in [
        "Сколько места осталось на диске команды в ГиБ?",
        "Наш SSO уже можно подключить?",
        "У нас ссылки можно расшарить на 2 дня?",
    ]:
        plan = constrain(empty.model_copy(), q, None)
        assert plan.account
        assert plan.search == ("диске" not in q)
    old = proposal("Поиск не работает", None).model_dump()
    for q in ["Внеси правку: только по утрам.", "Исправь текст: в выходные"]:
        assert constrain(empty.model_copy(), q, old).draft
        assert proposal(q, old).service_id == "search"
    assert proposal("Измени: на самом деле сломан вход", old).service_id == "auth"


def test_context_order_and_conflict():
    evidence = dict(
        question="Тариф?",
        API={"get_account": {"plan": "New"}},
        history=["x" * 600],
        memory=[{"claimed_plan": "Old"}, {"os": "BSD"}],
        documents=[{"source": "d v3", "body": "X" * 140}],
    )
    span = {}
    assemble(evidence, 360, span)
    assert len(compact(evidence)) == span["chars"] <= 360
    assert span["memory_keys"] == ["os"] and span["sources"] == ["d v3"]
    assert not evidence["history"] and "Old" not in compact(evidence)
    with pytest.raises(Stop, match="context_limit"):
        assemble(evidence, 1, {})


def test_primary_evidence():
    from nimbus.policy import exact_answer

    personal = dict(
        question="Какой формат я предпочитаю?",
        memory=[{"format": "XML"}],
        API={},
        documents=[],
        calculations={},
    )
    assert "XML" in exact_answer(personal)[1][0]
    personal["memory"] = []
    assert not exact_answer(personal)
    docs = [
        dict(scope="public", source="docs v8", body="Публичные ссылки на 32 часа."),
        dict(scope="tenant", source="hq v12", body="Публичные ссылки отключены."),
    ]
    mode, chunks = exact_answer(dict(personal, question="Можно расшарить ссылку?", documents=docs))
    assert mode == "scoped_policy" and "hq v12" in chunks[0] and "отключены" in chunks[0]
    assert "docs v8" in chunks[1] and "32 часа" in chunks[1]


async def test_citation_filter():
    from nimbus.agent import cited_stream

    async def pieces():
        for text in ["Общее [do", "cs v", "3]", ". [docs v1]", '[missing v11]["docs v3"]']:
            yield text

    assert (
        "".join([x async for x in cited_stream(pieces(), {"documents": [{"source": "docs v3"}]})])
        == "Общее [docs v3]. [docs v3]"
    )


def test_changed_file_limit_and_units():
    from nimbus.policy import exact_answer

    doc = dict(source="new v8", body="Размер файла. Plus — 1536 МиБ. Граница включается.")
    account = {"plan": "Plus"}
    for size, ok in [("1,5 ГиБ", True), ("1537 МиБ", False)]:
        question = "На нашем тарифе смогу загрузить " + size + "?"
        values = calculations(question, account, [doc])
        assert values["file_size"]["fits"] is ok
        mode, reply = exact_answer(
            dict(
                question=question,
                documents=[doc],
                API={"get_account": account},
                calculations=values,
            )
        )
        assert mode == "comparison" and "1536 МиБ [new v8]" in reply[0]
    assert not calculations("Загрузить 1 ГиБ и 5 ГиБ", account, [doc])
