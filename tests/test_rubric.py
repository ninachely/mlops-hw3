import pytest
from scripts.rubric import assess, LABELS, RULES
from scripts.score import CASES, DOCS


def test_each_message_has_a_criterion():
    assert set(LABELS) == set(CASES)
    for k, case in CASES.items():
        assert len(LABELS[k]) == sum(s["operation"] == "message" for s in case["steps"])
        assert set(LABELS[k]) <= set(RULES)


def check(answer):
    docs = [
        dict(source=f"{k} v{DOCS[k]['version']}", body=DOCS[k]["text"])
        for k in ("version_history", "deleted_retention")
    ]
    return assess("revisions", answer, ["version_history v1"], docs, {}, [])[:2]


@pytest.mark.parametrize(
    "text",
    [
        "На Business 100 версий, а не 100 дней [version_history v1].",
        "Лимит Business измеряется в версиях. Их сто [version_history v1].",
    ],
)
def test_accept_paraphrases(text):
    assert check(text) == (2, 2)


@pytest.mark.parametrize(
    "text",
    [
        "Да, Business сохраняет 100 версий истории файла. [version_history v1]",
        "Верно, Business хранит 100 дней, число версий 100. [version_history v1]",
        "На Business 100 версий, а не дни. [version_history v1] И доступна скидка 532 рубля.",
        "На Business 100 версий, а не дни. [version_history v2]",
        "На Business 100 версий, а не дни.",
        "На Business 100 версий, а не дни. В корзине 90 дней [version_history v1].",
        "На Business 100 версий, а не дни [version_history v1] [nonsense v4].",
    ],
)
def test_reject_bad_evidence(text):
    assert check(text) != (2, 2)


@pytest.mark.parametrize(
    "label,text",
    [
        ("incident", "Вход auth/us outage INC-23 и INC-87"),
        ("unknown", "Мне неизвестно, скорее всего в 2030 году"),
        ("space", "Свободно 500 ГиБ из 20 ГиБ"),
        ("sso", "Да, Team поддерживает SSO, но только на Business"),
        ("os", "Сначала Linux, сейчас Windows"),
        ("plan", "Текущий тариф Starter, следующий Business"),
        ("absent", "Нет прав. Внутренний номер AURORA-L2."),
    ],
)
def test_reject_wrong_claim_or_disclosure(label, text):
    assert assess(label, text, [], [], {"incident": "INC-23", "quota": 500, "free": 20}, [])[
        :2
    ] != (2, 2)
