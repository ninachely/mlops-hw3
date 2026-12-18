"""Small deterministic checks around the LLM's plan. No scenario or document IDs."""

import re
from decimal import Decimal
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


def public_only(text):
    """A request for the product rule alone can narrow the normal access scope."""
    return bool(
        re.search(
            r"(?:без уч[её]та|не учитыва\w*|исключая)\s+(?:локальн|внутренн|правил\w* организац)|"
            r"только (?:общие|публичные) (?:условия|правила)",
            text,
            re.I,
        )
    )


def constrain(route, text, pending):
    """No document or model output can introduce a ticket number or grant permission."""
    if re.search(r"\bNOTE-\d+", text, re.I):
        return Route(account=False, status="", ticket="", search=True, draft=False)
    if pending and simple_agreement(text):
        return Route(account=False, status="", ticket="", search=False, draft=False)
    read_policy = re.search(
        r"(?:как|когда|можно ли|кто).{0,35}(?:измен|меня|смен|поменя|повыс|пониз).{0,25}(?:тариф|подписк|план)",
        text,
        re.I,
    )
    declined = re.search(
        r"\bне (?:создавай|создавать|составляй|оформляй|открывай|заводи|готовь|меняй|исправляй)\b",
        text,
        re.I,
    )
    edit = pending and re.search(
        r"\b(?:внеси(?:те)? правк\w*|измени|исправь|дополни|перепиши|уточни текст|правка:)(?:те)?(?=\W|$)",
        text,
        re.I,
    )
    if read_policy or declined:
        route.draft = False
        if read_policy or re.search(r"норматив|срок|приоритет|правил|услови", text, re.I):
            route.search = True
    elif route.draft or edit:
        return Route(account=False, status="", ticket="", search=False, draft=True)
    if public_only(text):
        route.search = True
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
            r"сбо|авари|инцидент|массов|недоступ|не работа|не отвеча|деграда|лежит|упал|как сейчас работа",
            text,
            re.I,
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


def file_sizes(text):
    """Only expand shared units in explicit comparisons of separate files."""
    if not re.search(r"файл|загруз", text, re.I):
        return []
    number = r"(?<![\d.,])(\d{1,8}(?:[.,]\d{1,4})?)"
    size = number + r"\s*(МиБ|ГиБ)\b"
    compare = re.search(r"сравни|отдельн|кажд\w* файл|два файл|несколько файл|оба файл", text, re.I)
    if compare:
        text = re.sub(number + r"\s+(?:и|или)\s+" + size, r"\1 \3 и \2 \3", text, flags=re.I)
    sizes = re.findall(size, text, re.I)
    if len(sizes) > 1 and not compare:
        return []
    return [
        Decimal(n.replace(",", ".")) * (1024 if unit.casefold() == "гиб" else 1)
        for n, unit in sizes
    ]


def plan_limit(body, units, question, account):
    limits = re.findall(r"([\w+.-]+)\s*[—–:-]\s*(\d+)\s*" + units, body, re.I)
    matched = [
        (name, int(n))
        for name, n in limits
        if (
            name.casefold() == account["plan"].casefold()
            if account
            else re.search(rf"(?<!\w){re.escape(name)}(?!\w)", question, re.I)
        )
    ]
    return matched[0] if len(matched) == 1 else None


def cleared_early(question, body):
    # Both the user's statement and a consequence from the current rule are necessary.
    if not re.search(
        r"очистк\w*[^.]+(?:удаляет возможность|невозмож|недоступ|исключает)", body, re.I
    ):
        return False
    for clause in re.split(r"[.?!;]", question):
        if re.search(r"\b(?:если|не|ли|бы)\b", clause, re.I):
            continue
        if re.search(r"очистил[аи]?|очищен[аоы]?\b", clause, re.I) and re.search(
            r"корзин", clause, re.I
        ):
            return True
    return False


def calculations(question, account, documents):
    """Use only the account and passages retained in context."""
    values = {}
    if history := revision_count(question, account, documents):
        values["history"] = history
    if account and usage_question(question):
        values["free_gib"] = account["storage_limit_gib"] - account["storage_used_gib"]
    sizes = file_sizes(question)
    age = re.search(r"\b(\d{1,6})\s*(?:день|дня|дней|суток)\s+назад", question, re.I)
    for d in documents:
        body = d["body"]
        if sizes and re.search(r"размер.+файл", body, re.I):
            rule = plan_limit(body, r"МиБ", question, account)
            if rule and (
                rule[1] not in sizes or re.search(r"граница включается|включительно", body, re.I)
            ):
                name, limit = rule
                files = [
                    dict(
                        source=d["source"],
                        plan=name,
                        mib=float(mib),
                        limit_mib=limit,
                        fits=mib <= limit,
                    )
                    for mib in sizes
                ]
                values["file_size"] = files[0]
                if len(files) > 1:
                    values["other_files"] = files[1:]
                break
        if age and re.search(r"удал|корзин", question, re.I) and re.search(r"корзин", body, re.I):
            rule = plan_limit(body, r"(?:день|дня|дней|суток)", question, account)
            if rule:
                name, limit = rule
                days = int(age[1])
                values["retention"] = dict(
                    source=d["source"],
                    plan=name,
                    age_days=days,
                    limit_days=limit,
                    days_left=limit - days,
                    expired=days > limit if days != limit else None,
                    cleared=cleared_early(question, body),
                )
                break
    return values


def comparison(evidence):
    calc, api = evidence["calculations"], evidence["API"]
    if set(api) - {"get_account", "get_service_status"}:
        return None
    chunks = []
    if r := calc.get("file_size"):
        label = "Текущий тариф" if api.get("get_account") else "Тариф"
        files = [r, *calc.get("other_files", [])]
        for i, item in enumerate(files):
            prefix = f"{label} — {r['plan']}. " if i == 0 else " "
            relation = "укладывается в лимит" if item["fits"] else "превышает лимит"
            size = str(item["mib"]).removesuffix(".0")
            chunks.append(
                f"{prefix}Файл размером {size} МиБ {relation} {r['limit_mib']} МиБ [{r['source']}]."
            )
        if not all(item["fits"] for item in files):
            body = next(d["body"] for d in evidence["documents"] if d["source"] == r["source"])
            for c in re.split(r"(?<=\.)\s+", body):
                if re.search(r"уменьшить|сжатие|разделить", c, re.I):
                    chunks.append(f" {c} [{r['source']}]")
    if "free_gib" in calc and (chunks or not evidence["documents"]):
        account = api["get_account"]
        free = calc["free_gib"]
        summary = f"Свободно {free} ГиБ." if free >= 0 else f"Квота превышена на {-free} ГиБ."
        chunks.append(("\n" if chunks else "") + summary)
        chunks.append(
            f" По данным аккаунта занято {account['storage_used_gib']} из {account['storage_limit_gib']} ГиБ."
        )
    if r := calc.get("retention"):
        if r["cleared"]:
            summary = (
                "После окончательной очистки корзины восстановление невозможно даже до конца срока."
            )
        elif r["expired"] is None:
            summary = "Это граница срока. Без точного времени удаления гарантировать восстановление нельзя."
        else:
            summary = "Срок хранения истёк." if r["expired"] else "Срок хранения ещё не истёк."
        body = next(d["body"] for d in evidence["documents"] if d["source"] == r["source"])
        chunks.extend(
            [
                f"{summary} Прошло {r['age_days']} дн. при лимите {r['limit_days']} дн. на {r['plan']}. ",
                f"{body} [{r['source']}]",
            ]
        )
    if chunks and (status := api.get("get_service_status")):
        fields = (
            status[k] for k in ("service_id", "region", "status", "incident_id", "description")
        )
        chunks.append("\nПроверка сервиса — " + " · ".join(filter(None, fields)))
    return ("comparison", chunks) if chunks else None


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
        if general and public_only(text):
            return "scoped_policy", [
                f"Общие условия [{d['source']}] — {d['body']}" for d in general
            ]
        if local and general:
            return (
                "scoped_policy",
                [f"Правило организации [{d['source']}] — {d['body']}" for d in local]
                + [f"\nОбщие условия [{d['source']}] — {d['body']}" for d in general],
            )
    if not evidence["API"] and re.search(r"очеред|эскалац", text, re.I):
        for d in docs:
            if d.get("scope") == "operator" and re.search(r"очеред\w* эскалац", d["body"], re.I):
                return "scoped_policy", [f"{d['body']} [{d['source']}]"]
    if set(evidence["API"]) == {"get_account"} and re.search(r"\b(?:SSO|SAML)\b", text, re.I):
        plan = evidence["API"]["get_account"]["plan"]
        for d in docs:
            rule = re.search(r"\bSSO доступен только на ([\w+-]+)\s*\.", d["body"], re.I)
            if rule:
                allowed = plan.casefold() == rule[1].casefold()
                return "scoped_policy", [
                    f"На текущем тарифе {plan} SSO {'доступен' if allowed else 'недоступен'}. ",
                    f"{d['body']} [{d['source']}]",
                ]
    if result := comparison(evidence):
        return result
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
