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


def test_revision_count_uses_document_not_calendar():
    from nimbus.policy import exact_answer, file_history, revision_count

    docs = [
        dict(source="trash v9", body="Корзина. Lite — 60 дней."),
        dict(
            source="changes v16",
            body="Количество версий файла: Lite — 13, Pro — 87. Это не срок в днях.",
        ),
    ]
    for q in [
        "В Lite файл помнит историю за две недели?",
        "Сколько последних версий файла у тарифа Lite?",
        "На Lite есть тринадцать дней истории правок файла?",
    ]:
        assert file_history(q)
        count = revision_count(q, None, docs)
        assert count == dict(source="changes v16", plan="Lite", count=13)
        mode, parts = exact_answer(
            dict(question=q, documents=docs, API={}, calculations={"history": count})
        )
        answer = "".join(parts)
        assert (
            mode == "unit" and "13" in answer and "[changes v16]" in answer and "60" not in answer
        )
    assert (
        revision_count("Какова история файла на нашем тарифе?", {"plan": "Pro"}, docs)["count"]
        == 87
    )
    assert not revision_count("Сравни количество версий Lite и Pro", None, docs)
    assert not revision_count("Сколько версий файла на новом плане?", None, docs)
    assert not revision_count("Сколько версий на Lite?", None, docs[:1])
    assert not file_history("Как долго лежит удалённый файл в корзине?")
    assert not file_history("Сколько дней хранится история обращений?")


def test_refuse_ambiguous_consent_and_ground_ticket():
    empty = Route(account=False, status="", ticket="", search=False, draft=True)
    for yes in ("Да!", "Подтверждаю", "согласна"):
        assert not constrain(empty.model_copy(), yes, {"service_id": "auth"}).draft
    read = empty.model_copy(update={"draft": False, "ticket": "T222"})
    assert constrain(read, "Открой обращение T512", None).ticket == "T512"


def test_general_plan_and_changed_retry_policy():
    from nimbus.policy import supplements

    reading = Route(account=True, status="", ticket="", search=True, draft=False)
    assert not constrain(reading, "Подойдёт файл 3 ГиБ на Lite?", None).account
    evidence = {
        "question": "Пришёл 429 на Lite",
        "documents": [
            {
                "source": "limits v6",
                "body": "Лимит запросов. Лимит запросов на команду Lite — 83 в минуту.",
            }
        ],
    }
    assert "83 в минуту. [limits v6]" in "".join(supplements(evidence, "Повторите позже"))
    assert not list(supplements(evidence, "Лимит 83 в минуту."))


def test_joint_limits_and_outage_on_new_data():
    from nimbus.policy import exact_answer

    account = dict(plan="Pro", storage_limit_gib=177, storage_used_gib=152)
    incident = dict(
        service_id="upload",
        region="west",
        status="outage",
        incident_id="S-42",
        description="Ремонт",
    )
    docs = [dict(source="limits v9", body="Размер файла. Pro — 1280 МиБ. Граница включается.")]
    q = "Сколько места свободно? Сравни два файла 1,25 ГиБ и 1280,1 МиБ. Сбой загрузки?"
    api = dict(get_account=account, get_service_status=incident)
    values = calculations(q, account, docs)
    assert values["file_size"]["fits"] and not values["other_files"][0]["fits"]
    answer = "".join(
        exact_answer(dict(question=q, documents=docs, API=api, calculations=values))[1]
    )
    for term in ("25 ГиБ", "S-42", "west", "outage", "1280.1", "limits v9"):
        assert term in answer
    for q in ["Два файла 12 или 13 МиБ", "Сравни файлы 12 МиБ и 13 МиБ"]:
        assert calculations(q, account, docs)["file_size"]["mib"] == 12
    assert not calculations(
        "На Pro и Plus можно загрузить файл на 27 МиБ?",
        None,
        [dict(source="new", body="Размер файла. Pro — 28 МиБ. Plus — 26 МиБ.")],
    )


def test_cleanup_needs_user_statement_and_current_rule():
    doc = dict(source="bin v3", body="Корзина. Plus — 9 дней.")
    rule = dict(doc, body=doc["body"] + " Очистка корзины исключает восстановление.")
    day = "На Plus файл удалён 9 дней назад. "
    q = day + "Вчера очистил корзину."
    assert not calculations(q, None, [doc])["retention"]["cleared"]
    calc = calculations(q, None, [rule])["retention"]
    assert calc["cleared"] and calc["expired"] is None
    for phrase in ("Корзину не очистил.", "А если бы я очистил корзину?"):
        assert not calculations(day + phrase, None, [rule])["retention"]["cleared"]


def test_access_depends_on_actual_plan_and_rule():
    from nimbus.policy import exact_answer

    doc = dict(source="identity v6", body="SAML SSO доступен только на Enterprise.")
    for plan, word in [("Enterprise", " доступен."), ("Business", " недоступен.")]:
        answer = exact_answer(
            dict(
                question="У нас есть SSO?",
                API={"get_account": {"plan": plan}},
                documents=[doc],
                calculations={},
            )
        )
        assert word in answer[1][0] and "[identity v6]" in answer[1][1]
    assert not exact_answer(
        dict(
            question="У нас есть SSO?",
            API={"get_account": {"plan": "Free"}},
            documents=[dict(doc, body="SSO имеет ограничения.")],
            calculations={},
        )
    )


def test_wrong_suggestion_does_not_replace_draft():
    wrong = Route(account=False, status="", ticket="", search=False, draft=True)
    for q in ["Когда можно поменять тариф?", "Не оформляй заявку, какой срок у P1?"]:
        route = constrain(wrong.model_copy(), q, {"service_id": "search"})
        assert route.search and not route.draft
