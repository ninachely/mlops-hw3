from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Service = Literal["upload", "search", "auth"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Account(Strict):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class StatusArgs(Strict):
    service_id: Service


class Status(StatusArgs):
    region: str
    status: str
    incident_id: str | None
    description: str


class TicketArgs(Strict):
    ticket_id: str = Field(pattern=r"^T[0-9]{1,18}$")


class Draft(StatusArgs):
    subject: str = Field(min_length=1, max_length=150)
    description: str = Field(min_length=1, max_length=1500)
    priority: Literal["P1", "P2", "P3"]


class CreateArgs(Draft):
    proposal_id: str = Field(pattern="^[0-9a-f]{32}$")


class Ticket(Draft, TicketArgs):
    user_id: str
    tenant_id: str
    status: str


class Query(Strict):
    query: str = Field(min_length=1, max_length=1200)


class Source(Strict):
    document_id: str
    version: int
    chunk_id: int
    body: str
    title: str
    scope: str


class Evidence(Strict):
    documents: list[Source]
    blocked: list[str]


class Command(Strict):
    name: str
    args: dict


class Chat(Strict):
    session: str = Field(pattern=r"^[\w-]{1,80}$")
    text: str = Field(min_length=1, max_length=1000)
    idempotency_key: str = Field(min_length=1, max_length=100)


class Confirm(Strict):
    session: str = Field(pattern=r"^[\w-]{1,80}$")
    proposal_id: str = Field(pattern="^[0-9a-f]{32}$")
    idempotency_key: str = Field(min_length=1, max_length=100)


class Fact(Strict):
    value: str = Field(min_length=1, max_length=320)


TOOLS = {
    "search_knowledge": (Query, Evidence),
    "get_account": (Strict, Account),
    "get_service_status": (StatusArgs, Status),
    "get_ticket": (TicketArgs, Ticket),
    "create_ticket": (CreateArgs, Ticket),
}


class Route(Strict):
    account: bool
    status: Literal["", "upload", "auth", "search"]
    ticket: str = Field(pattern=r"^(T[0-9]{1,18})?$")
    search: bool
    draft: bool
