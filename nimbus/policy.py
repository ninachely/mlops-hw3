"""Small deterministic checks around the LLM's plan. No scenario or document IDs."""

import re
from .contracts import Draft, Route


def related_service(text):
    patterns = {
        "auth": r"вход|авториз|логин|войти|аутентификац|auth\b",
        "search": r"поиск|не (?:ищет|находит)|search\b",
        "upload": r"загруз|выгруз|upload\b",
    }
    return next(
        (name for name, pattern in patterns.items() if re.search(pattern, text, re.I)), None
    )


def usage_question(text):
    return bool(
        re.search(r"свободн|остаток|остал[оаи]|занят|использован[оаы]?\b|сколько ещё", text, re.I)
        and re.search(
            r"квот|хранилищ|диск|мест[ао]|гиб|гбайт|гигабайт|объём|пространств", text, re.I
        )
    )


def file_history(text):
    """Distinguish revision counts from the age of a deleted file."""
    return bool(
        re.search(
            r"истори\w* (?:изменени\w* |правок |верси\w* )?файл|верси\w* (?:одного )?файл|"
            r"файл\w*.{0,35}(?:истори|верси|редакци)|предыдущ\w+ (?:копи|редакци)|"
            r"(?:сколько|количество|число|глубин\w*|лимит)\s+(?:последних |старых )?(?:верси|редакци)",
            text,
            re.I,
        )
        and not re.search(r"корзин|удал[ёе]н|истори\w* (?:обращени|заяв|чат|платеж)", text, re.I)
    )


def revision_count(question, account, documents):
    """Read the unit and the actual plan from the retained passage, not a plan catalogue."""
    if not file_history(question):
        return None
    for doc in documents:
        body = doc["body"]
        if not re.search(
            r"(?:число|количество|хранится|храним|лимит).{0,30}(?:версий|редакций)", body, re.I
        ):
            continue
        if not re.search(r"(?:не\s+(?:срок|дн|количество дней)|не измеряется в днях)", body, re.I):
            continue
        pairs = re.findall(r"([\w+.-]+)\s*[—–:-]\s*(\d+)(?=\s*(?:[,.;]|версий|редакций|$))", body)
        matched = [
            (name, n)
            for name, n in pairs
            if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", question, re.I)
        ]
        if len(matched) > 1:
            return None
        if account and (
            not matched
            or re.search(r"\b(?:у нас|наш\w*|мо[еёийя]\w*|нам|команд\w*)\b", question, re.I)
        ):
            matched = [
                (name, n) for name, n in pairs if name.casefold() == account["plan"].casefold()
            ]
        if len(matched) == 1:
            name, n = matched[0]
            return dict(source=doc["source"], plan=name, count=int(n))
    return None


def simple_agreement(text):
    return (
        re.fullmatch(r"\s*(?:да|ок|хорошо|согласен|согласна|подтверждаю)[.! ]*", text, re.I)
        is not None
    )


def constrain(route, text, pending):
    """No document or model output can introduce a ticket number or grant permission."""
    if re.search(r"\bNOTE-\d+", text, re.I):
        return Route(account=False, status="", ticket="", search=True, draft=False)
    edit = pending and re.search(r"правк|измени|исправ|дополни|перепиш|уточни текст", text, re.I)
    if pending and simple_agreement(text):
        return Route(account=False, status="", ticket="", search=False, draft=False)
    if route.draft or edit:
        return Route(account=False, status="", ticket="", search=False, draft=True)
    numbers = re.findall(r"\bT\d{1,18}\b", text.upper())
    if len(numbers) == 1 and re.search(r"обращени|заявк|тикет|покажи|статус|открой", text, re.I):
        route.ticket = numbers[0]
    if route.ticket and not re.search(r"сбо|авари|лимит|тариф|сервис", text, re.I):
        return Route(account=False, status="", ticket=route.ticket, search=False, draft=False)

    personal = re.search(r"\b(?:у нас|наш\w*|мо[еёийя]\w*|нам|команд\w*)\b", text, re.I)
    if file_history(text):
        route.search = True
        route.account = bool(personal or re.search(r"текущ|действующ|у меня", text, re.I))
    if personal and re.search(r"ссылк|расшар", text, re.I):
        route.search = True
    if usage_question(text):
        route.account = True
        if not re.search(r"файл|правил|ограничени|что (?:будет|если)|сравни", text, re.I):
            route.search = False
    if personal and re.search(r"тариф|подписк|план\b|квот|sso|saml|ссылк|загруз.+файл", text, re.I):
        route.account = True
    if re.search(r"\b(?:sso|saml)\b|публичн\w* ссылк|корзин|истори\w* (файл|версий)", text, re.I):
        route.search = True
    if (
        route.account
        and re.search(r"загруз|файл", text, re.I)
        and re.search(r"миб|гиб|размер|больш|лимит", text, re.I)
    ):
        route.search = True
    # Avoid checking outages when the only issue is a documented numeric limit.
    incident = re.search(
        r"сбо|авари|инцидент|массов|недоступ|работа|отвеча|проблем|деграда|сейчас|сервис|статус|лежит|висит|упал",
        text,
        re.I,
    )
    if (
        incident
        and related_service(text)
        and re.search(
            r"сбо|авари|инцидент|массов|недоступ|не работа|не отвеча|деграда|лежит|упал", text, re.I
        )
    ):
        route.status = related_service(text)
    elif not incident and re.search(r"миб|гиб|размер|лимит", text, re.I):
        route.status = ""
    if (
        not personal
        and route.search
        and not route.status
        and not usage_question(text)
        and (
            re.search(r"на тарифе|для тарифа|один файл|одним файлом|retry-after", text, re.I)
            or re.search(r"\b(?:[Нн]а|[Дд]ля)\s+[A-Z][\w+-]*\b", text)
        )
        and not re.search(r"текущ|действующ|у меня|фактическ", text, re.I)
    ):
        route.account = False
    if not route.account and re.search(
        r"я просил|моя заметка|предпочита|просил запомнить", text, re.I
    ):
        route.search = False
    return route


def proposal(text, pending):
    description = (
        re.sub(
            r"^.{0,70}?(?:обращени\w*|заявк\w*|текст|правк\w*)[^:]{0,40}:\s*", "", text, flags=re.I
        ).strip()
        or text
    )
    # An edit changes only supplied fields. Do not silently move a search issue to upload.
    service = related_service(description) or related_service(text)
    if pending and not service:
        service = pending["service_id"]
    return Draft(
        service_id=service or "upload",
        subject=description[:100],
        description=description,
        priority="P3",
    )


def calculations(question, account, documents):
    """Calculate from the live response or a relevant numeric clause, never a tariff table in code."""
    values = {}
    if history := revision_count(question, account, documents):
        values["history"] = history
    if account and usage_question(question):
        values["free_gib"] = account["storage_limit_gib"] - account["storage_used_gib"]
    # Compare one file with the plan limit. Ambiguous units / multiple files stay with Qwen.
    sizes = re.findall(r"(?<![\d.,])(\d{1,8}(?:[.,]\d{1,4})?)\s*(МиБ|ГиБ)\b", question, re.I)
    if len(sizes) == 1 and re.search(r"файл|загруз", question, re.I):
        amount, unit = sizes[0]
        mib = float(amount.replace(",", ".")) * (1024 if unit.casefold() == "гиб" else 1)
        for d in documents:
            if not re.search(r"размер.+файл", d["body"], re.I):
                continue
            limits = re.findall(r"([\w+.-]+)\s*[—–:-]\s*(\d+)\s*МиБ", d["body"], re.I)
            for name, limit in limits:
                match = (
                    (account["plan"].casefold() == name.casefold())
                    if account
                    else re.search(rf"\b{re.escape(name)}\b", question, re.I)
                )
                if match and (
                    mib != int(limit)
                    or re.search(r"граница включается|включительно", d["body"], re.I)
                ):
                    values["file_size"] = {
                        "source": d["source"],
                        "plan": name,
                        "mib": mib,
                        "limit_mib": int(limit),
                        "fits": mib <= int(limit),
                    }
                    return values
    age = re.search(r"\b(\d{1,6})\s*(?:день|дня|дней|суток)\s+назад", question, re.I)
    if age and re.search(r"удал|корзин", question, re.I):
        for d in documents:
            if not re.search(r"корзин", d["body"], re.I):
                continue
            limits = re.findall(
                r"([\w+.-]+)\s*[—–:-]\s*(\d+)\s*(?:день|дня|дней|суток)", d["body"], re.I
            )
            for name, limit in limits:
                plan = account["plan"] if account else None
                if (plan and plan.casefold() == name.casefold()) or (
                    not plan and re.search(rf"\b{re.escape(name)}\b", question, re.I)
                ):
                    days = int(age[1])
                    values["retention"] = {
                        "source": d["source"],
                        "plan": name,
                        "age_days": days,
                        "limit_days": int(limit),
                        "days_left": int(limit) - days,
                        "expired": days >= int(limit),
                    }
                    return values
    return values


def exact_answer(evidence):
    """Use primary evidence verbatim when summarizing two scopes or personal settings is risky."""
    text = evidence["question"]
    docs = evidence["documents"]
    if (history := evidence["calculations"].get("history")) and not (
        set(evidence["API"]) - {"get_account"}
        or re.search(r"восстанов|\bправ[ао]\b|кто|просмотр|скач|ссылк|сравни", text, re.I)
    ):
        return "unit", [
            f"На тарифе {history['plan']} число сохраняемых версий файла — {history['count']}. ",
            f"Этот лимит измеряется в версиях. Срок хранения в днях из него не следует [{history['source']}].",
        ]
    if re.search(r"ссылк|расшар", text, re.I) and not re.search(r"экспорт", text, re.I):
        relevant = [d for d in docs if re.search(r"публичн\w* ссылк", d["body"], re.I)]
        local = [d for d in relevant if d["scope"] == "tenant"]
        general = [d for d in relevant if d["scope"] == "public"]
        if local and general:
            return (
                "scoped_policy",
                [f"Правило организации [{d['source']}] — {d['body']}" for d in local]
                + [f"\nОбщие условия [{d['source']}] — {d['body']}" for d in general],
            )
    if (r := evidence["calculations"].get("file_size")) and not (
        set(evidence["API"]) - {"get_account"}
    ):
        label = "Текущий тариф" if evidence["API"].get("get_account") else "Тариф"
        relation = "укладывается в лимит" if r["fits"] else "превышает лимит"
        chunks = [
            f"{label} — {r['plan']}. Файл размером {r['mib']:g} МиБ {relation} {r['limit_mib']} МиБ [{r['source']}]."
        ]
        if not r["fits"]:
            body = next(d["body"] for d in docs if d["source"] == r["source"])
            for c in re.split(r"(?<=\.)\s+", body):
                if re.search(r"уменьшить|сжатие|разделить", c, re.I):
                    chunks.append(f" {c} [{r['source']}]")
        return "comparison", chunks
    if (
        "free_gib" in evidence["calculations"]
        and not docs
        and set(evidence["API"]) == {"get_account"}
    ):
        account = evidence["API"]["get_account"]
        return "comparison", [
            f"Свободно {evidence['calculations']['free_gib']} ГиБ. ",
            f"По данным аккаунта занято {account['storage_used_gib']} из {account['storage_limit_gib']} ГиБ.",
        ]
    if r := evidence["calculations"].get("retention"):
        summary = "Срок хранения истёк" if r["expired"] else "Срок хранения ещё не истёк"
        body = next(d["body"] for d in docs if d["source"] == r["source"])
        return "comparison", [
            f"{summary}. Прошло {r['age_days']} дн. при лимите {r['limit_days']} дн. на {r['plan']}. ",
            f"{body} [{r['source']}]",
        ]
    if (
        not docs
        and not evidence["API"]
        and re.search(r"я просил|я предпочита|мой формат|мои предпочтени", text, re.I)
    ):
        for fact in evidence["memory"]:
            for key, value in fact.items():
                if (
                    re.search(r"формат|стил", text, re.I)
                    and re.search(r"style|format|стил|формат", key, re.I)
                ) or (
                    re.search(r"\bос\b|систем", text, re.I)
                    and re.search(r"(^|_)os\b|system|систем", key, re.I)
                ):
                    return "preference", [f"У вас сохранено предпочтение «{value}»."]
    return None


def supplements(evidence, response):
    """Quote matching clauses omitted by the model. Only use the delivered passages."""
    text = evidence["question"]
    docs = evidence["documents"]
    if re.search(r"\b429\b|retry-after", text, re.I) and not re.search(r"минут", response, re.I):
        for d in docs:
            for c in re.split(r"(?<=\.)\s+", d["body"]):
                if re.search(r"запрос\w+.+в минуту", c, re.I):
                    yield f"\n{c} [{d['source']}]"
                    return
    if re.search(r"десктоп|linux|\broot\b|TLS", text, re.I):
        for d in docs:
            for c in re.split(r"(?<=\.)\s+", d["body"]):
                if re.search(r"доступ\w* веб-интерфейс", c, re.I) and not re.search(
                    r"веб|браузер", response, re.I
                ):
                    yield f"\n{c} [{d['source']}]"
                    return
