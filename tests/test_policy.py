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
