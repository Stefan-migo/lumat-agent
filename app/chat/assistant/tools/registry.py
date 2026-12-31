"""Allow-listed, typed assistant tools.

Tool handlers return plain bounded data and receive the request transaction
directly. They never call panel routes.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from itertools import zip_longest
import hashlib
import inspect
import json
import logging
from typing import Annotated, Any, Callable, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictInt, field_validator, model_validator
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.models import AssistantAttachment, Customer, CustomerState, InternalChatThread, KbVisibility, MemoryVisibility, User, UserRole
from app.chat.assistant.approval import (
    EXECUTION_CONTEXT_PROVIDERS,
    ActorAuthorizationRevoked,
    ToolValidationError,
    actor_binding,
    approval_operation_id,
    execution_context_inputs,
    execution_context_mismatch,
    issue_approval,
    revalidate_actor_authorization,
    validate_execution,
)
from app.chat.assistant.budgets import PROJECT_READ_FILE_PAGE_LIMIT
from app.db import release_transaction
from app.chat.assistant.tools import fetch as webfetch
from app.chat.assistant.tools import search as websearch
from app.chat.assistant.tools.search import SearchFailure
from app.services import assistant_artifacts, automation_installations, cases, chat_simulation, chat_regression, customers, kb, notify, project_files, projects, recipes, relations, scheduling, tukulpan as memory, users
from app.services.settings import ASSISTANT_WRITABLE_SETTINGS, get_hours_timezone

logger = logging.getLogger(__name__)

MAX_ITEMS = 20


class ApprovalClass(str, Enum):
    """How one tool's write is gated, decided where the tool itself is defined.

    The class is the only authority for an approval: `nodes.guardrails` and `nodes.execute` ask the
    definition, so the planner's own `requires_approval` (model output) can never authorize a write.
    Three cases, no fourth: a policy engine here would be a place for the answer to hide.
    """

    # Reads: the tool answers from state it does not change. Never pauses.
    READ_ONLY = "read_only"
    # Writes that are reversible and bounded to the caller's own scope. Never pauses.
    LOW_RISK_WRITE = "low_risk_write"
    # Writes another operator or a customer can observe, or that install something permanent.
    # Always pauses for an approval bound to the exact arguments.
    APPROVED_WRITE = "approved_write"
MEMORY_SEARCH_CONTENT_LIMIT = 2_000
USER_AXIS_LIMIT = 2
# Own reads are a compact recall digest, so legacy rows cannot expose unbounded
# content; 500 characters keeps enough context for the assistant without adding a config knob.
MEMORY_READ_DIGEST_CONTENT_LIMIT = 500
# A personal read is a plain recall digest. Its row travels to a caller that reads prose, so
# the embedding vector and the internal bookkeeping columns are left behind.
PERSONAL_MEMORY_READ_FIELDS = ("id", "tipo", "titulo", "contenido", "topic_key", "updated_at")
# The customer id shape is a contract value the planner cannot derive from prose.
_CUSTOMER_ENTITY_PATTERN = r"^(?:customer:\d+|\d+)$"


class ToolExecutionError(RuntimeError):
    """A declared tool failed without authorizing another tool call."""


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)
    offset: int = Field(default=0, ge=0, le=10_000)


class QueryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)
    offset: int = Field(default=0, ge=0, le=10_000)


class CapabilitiesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppointmentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class CasesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class OperationalHistoryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class CustomerCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=200)
    comuna: str | None = Field(default=None, max_length=100)
    address: str | None = Field(default=None, max_length=2000)


class CustomerUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)
    name: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=200)
    comuna: str | None = Field(default=None, max_length=100)
    address: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def require_profile_field(self):
        if not (self.model_fields_set & {"name", "email", "comuna", "address"}):
            raise ValueError("at least one profile field is required")
        return self


class CustomerSetStateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)
    state: Literal[
        "nuevo",
        "contactado",
        "pendiente",
        "agendado",
        "en_evaluacion",
        "finalizado",
        "cancelado",
        "postventa",
    ]
    reason: str | None = Field(default=None, max_length=500)


class CustomerIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)


class CustomerMergeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)
    other_customer_id: int = Field(gt=0)


class KbArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=5)


class KpiArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_days: int = Field(default=7, ge=1, le=31)


class ChatbotMetricsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_days: int = Field(default=7, ge=1, le=31)


class ChatbotSimulateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(min_length=1, max_length=6)


class ChatbotEvalRegressionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenarios: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1, max_length=3)
    baseline_run_tag: str = Field(min_length=1, max_length=80)


class ChatbotConversationsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_days: int = Field(default=7, ge=1, le=31)
    signal: Literal["escalation", "unknown_intent", "kb_miss", "any"] = "any"
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class ConversationTranscriptArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)
    # Ten messages plus their events is what the detail share holds with readable bodies: forty rows
    # spend almost the whole allowance on structure alone and leave ~20 characters per message. A
    # wider window is still available by asking for it, bounded as everything else is.
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class ConversationGetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)


class ConversationSetStateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)
    state: str

    @field_validator("state")
    @classmethod
    def validate_state(cls, value):
        from app.services import conversations

        return conversations.validate_conversation_state(value).value


class ConversationAssignArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)
    responsible_id: StrictInt | None

    @field_validator("responsible_id")
    @classmethod
    def validate_responsible_id(cls, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("responsible_id must be a positive integer or null")
        return value


class ConversationReplyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=4096)

    @field_validator("text")
    @classmethod
    def validate_text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text cannot be empty")
        return value


class ConversationRetryMessageArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)
    message_id: int = Field(gt=0)


class FailedMessagesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int | None = Field(default=None, gt=0)
    customer_id: int | None = Field(default=None, gt=0)
    date_from: date | None = None
    date_to: date | None = None
    since_hours: int | None = Field(default=None, ge=1, le=744)
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)

    @model_validator(mode="after")
    def validate_time_range(self):
        if self.date_from is not None and self.date_to is not None and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        if self.since_hours is not None and (self.date_from is not None or self.date_to is not None):
            raise ValueError("since_hours cannot be combined with date_from or date_to")
        if self.date_to is not None and self.date_to >= date.max:
            raise ValueError(
                "date_to must be earlier than 9999-12-31: the exclusive upper bound would overflow"
            )
        return self


class CaseGetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: int = Field(gt=0)


class CaseCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)
    # The 100-character ceiling belongs to the domain rule, which trims first:
    # a raw `max_length` here would reject `"  " + 99 chars` that the panel
    # accepts, giving the two channels different service contracts.
    service: str = Field(min_length=1)
    summary: str | None = Field(default=None, max_length=6000)
    amount: StrictInt | None = None

    @field_validator("service")
    @classmethod
    def validate_service(cls, value: str) -> str:
        # U1: the domain owns the service contract (trim, non-empty, <=100).
        return cases.validate_case_service(value)

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value):
        return cases.validate_case_amount(value)


class CaseUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: int = Field(gt=0)
    status: str | None = None
    priority: str | None = None
    responsible_id: StrictInt | None = None
    amount: StrictInt | None = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, value):
        if value is None:
            return None
        return cases.validate_case_status(value)

    @field_validator("priority")
    @classmethod
    def validate_priority(cls, value):
        if value is None:
            return None
        return cases.validate_case_priority(value)

    @field_validator("responsible_id")
    @classmethod
    def validate_responsible_id(cls, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("responsible_id must be a positive integer")
        return value

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value):
        return cases.validate_case_amount(value)

    @model_validator(mode="after")
    def require_meaningful_field(self):
        if self.status is not None:
            return self
        if self.model_fields_set & {"priority", "responsible_id", "amount"}:
            return self
        raise ValueError("at least one case field is required")

    def model_dump(self, **kwargs):
        # canonical_arguments() hashes parsed.model_dump() and execute_tool re-validates that
        # dict, so omitted-vs-explicit-null for amount/priority/responsible_id must survive the
        # approval round-trip; default to exclude_unset=True for that reason.
        kwargs.setdefault("exclude_unset", True)
        return super().model_dump(**kwargs)


class AssignableUsersArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: Literal["cases", "conversations"]
    query: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class SettingsUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=100)
    value: Any


class SettingsRevertArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=0)


class SettingsReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str | None = Field(default=None, min_length=1, max_length=100)


class _MemoryReadBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str | None = Field(default=None, max_length=255)
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class _MemorySearchBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=10)


class _OwnMemoryArgs(_MemoryReadBase):
    scope: Literal["own"]
    entity_id: None = None


class _CustomerMemoryArgs(_MemoryReadBase):
    scope: Literal["customer"]
    entity_id: str = Field(min_length=1, max_length=100, pattern=_CUSTOMER_ENTITY_PATTERN)


class _PersonalMemoryArgs(_MemoryReadBase):
    """The authenticated user's own memory axis (S16).

    `entity_id` is declared only so the handler — not the generic argument wrapper — can
    refuse caller-supplied identity with a message that names it; the entity is always
    derived from the authenticated `owner_id`.
    """

    scope: Literal["personal"]
    entity_id: str | None = None


class _OwnMemorySearchArgs(_MemorySearchBase):
    scope: Literal["own"]
    entity_id: None = None


class _CustomerMemorySearchArgs(_MemorySearchBase):
    scope: Literal["customer"]
    entity_id: str = Field(min_length=1, max_length=100, pattern=_CUSTOMER_ENTITY_PATTERN)


class _PersonalMemorySearchArgs(_MemorySearchBase):
    scope: Literal["personal"]
    entity_id: str | None = None
    limit: int = Field(default=5, ge=1, le=MAX_ITEMS)


_MemoryRead = Annotated[
    _OwnMemoryArgs | _CustomerMemoryArgs | _PersonalMemoryArgs,
    Field(discriminator="scope"),
]
_MemorySearch = Annotated[
    _OwnMemorySearchArgs | _CustomerMemorySearchArgs | _PersonalMemorySearchArgs,
    Field(discriminator="scope"),
]


class MemoryArgs(RootModel[_MemoryRead]):
    """memory.read arguments. Own memory is the default thread/project union."""

    @model_validator(mode="before")
    @classmethod
    def default_scope(cls, value):
        if isinstance(value, dict) and "scope" not in value:
            return {**value, "scope": "own"}
        return value


class MemorySearchArgs(RootModel[_MemorySearch]):
    """memory.search arguments. Own memory is the default thread/project union."""

    @model_validator(mode="before")
    @classmethod
    def default_scope(cls, value):
        if isinstance(value, dict) and "scope" not in value:
            return {**value, "scope": "own"}
        return value


class MemoryWriteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    titulo: str = Field(min_length=1, max_length=200)
    contenido: str = Field(min_length=1, max_length=2000)
    topic_key: str = Field(min_length=1, max_length=200, pattern=r"^agent:")
    tipo: Literal["decision", "discovery", "pattern", "preference"]
    visibility: Literal["thread", "global", "user"] = "global"
    handoff: bool = Field(
        default=False,
        description="True when this memory leaves a continuation point—an open thread of work or the ordering of pending tasks—so later turns prioritize it.",
    )


class MemoryUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    titulo: str | None = Field(default=None, min_length=1, max_length=200)
    contenido: str | None = Field(default=None, min_length=1, max_length=2000)
    tipo: Literal["decision", "discovery", "pattern", "preference"] | None = None

    @model_validator(mode="after")
    def require_patch(self):
        if self.titulo is None and self.contenido is None and self.tipo is None:
            raise ValueError("memory.update requires at least one field")
        return self


class MemoryDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)


class WebSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=5)


class WebFetchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2_000)


class RecipeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipe_id: str = Field(min_length=1, max_length=100)
    parameters: dict[str, Any] = Field(default_factory=dict)


# A listing's default page has to fit its share of the evidence box with every row whole; a wider page
# is still available, and degrades by naming the steps it omitted instead of shredding the rows it kept.
_LISTING_PAGE_DEFAULT = 10


class ProjectListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=_LISTING_PAGE_DEFAULT, ge=1, le=MAX_ITEMS)


class ProjectFindArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)


class ProjectCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    purpose: str = Field(min_length=1, max_length=500)


class ProjectRenameArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)


class ProjectArchiveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(min_length=1, max_length=100)


class ProjectMergeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=100)
    target: str = Field(min_length=1, max_length=100)


class ProjectListFilesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=_LISTING_PAGE_DEFAULT, ge=1, le=MAX_ITEMS)


# Page-size arithmetic and its metadata reserve are documented in budgets.py.
def _project_read_file_page_limit() -> int:
    return PROJECT_READ_FILE_PAGE_LIMIT


class ProjectReadFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: int = Field(gt=0)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=PROJECT_READ_FILE_PAGE_LIMIT, ge=1, le=PROJECT_READ_FILE_PAGE_LIMIT)

    @field_validator("limit", mode="before")
    @classmethod
    def clamp_evidence_page_limit(cls, value: object) -> object:
        if value is None:
            return PROJECT_READ_FILE_PAGE_LIMIT
        numeric = value
        if isinstance(value, str):
            try:
                numeric = int(value)
            except ValueError:
                return value
        # JSON has one number type: a model that asks for 6000.0 means the same page as one that asks
        # for 6000, and answering one of them with a rejected plan is the defect this ceiling exists
        # to avoid. A fractional limit is still refused -- it is not a page size anyone can read.
        if isinstance(numeric, float) and numeric.is_integer():
            numeric = int(numeric)
        if isinstance(numeric, int) and not isinstance(numeric, bool):
            return min(numeric, PROJECT_READ_FILE_PAGE_LIMIT)
        return value


class ProjectFileSaveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=200_000)
    folder: str | None = Field(default=None, max_length=120)

    @field_validator("filename")
    @classmethod
    def require_text_filename(cls, value: str) -> str:
        from pathlib import Path

        if Path(value).suffix.lower() not in {".md", ".txt", ".csv"}:
            raise ValueError("project file writes support text files only (.md, .txt, .csv)")
        return value


class ProjectFileReplacement(BaseModel):
    """One unique-text substitution inside an existing project file."""

    model_config = ConfigDict(extra="forbid")
    old_text: str = Field(
        min_length=1,
        max_length=200_000,
        description="Exact text to replace; it must occur exactly once in the stored file.",
    )
    new_text: str = Field(
        max_length=200_000,
        description="Text that replaces old_text; an empty string deletes it.",
    )


class ProjectFileUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: int = Field(gt=0)
    content: str | None = Field(
        default=None,
        min_length=1,
        max_length=200_000,
        description="Complete new file content. Use replacements instead for a small targeted change.",
    )
    replacements: list[ProjectFileReplacement] | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description=(
            "Ordered unique-text replacements applied to the stored file; each old_text must occur "
            "exactly once. Mutually exclusive with content."
        ),
    )

    @model_validator(mode="after")
    def require_one_update_form(self):
        if self.content is None and self.replacements is None:
            raise ValueError("provide content or replacements")
        if self.content is not None and self.replacements is not None:
            raise ValueError("provide content or replacements, not both")
        return self


class ViewImageArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["project", "thread"]
    id: int = Field(gt=0)


class KbProposeDocumentArgs(BaseModel):
    """One knowledge document the assistant proposes to the customer corpus (S1).

    The WhatsApp bot retrieves with `audience=customer` and `global_only=True`
    (`app/chat/nodes/respond.py:305`), so `visibility` is required rather than
    defaulted: the proposal has to state whether it changes customer answers.
    A default would also break its own approval — the plan issues the digest over
    the raw arguments (`app/chat/assistant/nodes.py:843`) while execution digests
    `model_dump()`, where a defaulted field is materialized.

    The validators below only reject unsafe values; they never rewrite one.
    """

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=3, max_length=200)
    content: str = Field(min_length=1, max_length=200_000)
    visibility: Literal["customer", "internal"]

    @field_validator("title")
    @classmethod
    def require_a_real_title(cls, value: str) -> str:
        if len(" ".join(value.split())) < 3:
            raise ValueError("document title must carry at least three characters")
        return value

    @field_validator("content")
    @classmethod
    def require_real_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("document content must not be blank")
        return value


class ArtifactSaveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=assistant_artifacts.MAX_ARTIFACT_CONTENT_CHARS)


class ArtifactUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: int = Field(gt=0)
    content: str = Field(min_length=1, max_length=assistant_artifacts.MAX_ARTIFACT_CONTENT_CHARS)


class ArtifactDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: int = Field(gt=0)


class PdfTable(BaseModel):
    model_config = ConfigDict(extra="forbid")
    columns: list[str] = Field(min_length=1, max_length=8)
    rows: list[list[str]] = Field(default_factory=list, max_length=200)

    @field_validator("columns")
    @classmethod
    def validate_columns(cls, value: list[str]) -> list[str]:
        if any(len(column) > 200 for column in value):
            raise ValueError("PDF table cells must be at most 200 characters")
        return value

    @field_validator("rows")
    @classmethod
    def validate_rows(cls, value: list[list[str]]) -> list[list[str]]:
        if any(len(cell) > 200 for row in value for cell in row):
            raise ValueError("PDF table cells must be at most 200 characters")
        return value


class PdfSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heading: str = Field(min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=4000)
    table: PdfTable | None = None


class ArtifactPdfArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=300)
    sections: list[PdfSection] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def validate_aggregate_content(self):
        content_length = len(self.title) + len(self.subtitle or "")
        for section in self.sections:
            content_length += len(section.heading) + len(section.body or "")
            if section.table is not None:
                content_length += sum(map(len, section.table.columns))
                content_length += sum(len(cell) for row in section.table.rows for cell in row)
        if content_length > 60_000:
            raise ValueError("PDF report content must not exceed 60000 characters")
        return self

    @field_validator("filename")
    @classmethod
    def validate_pdf_filename(cls, value: str) -> str:
        if not value.endswith(".pdf"):
            raise ValueError("filename must end in .pdf")
        return value


class _ExplicitProjection(dict):
    """A bounded field projection whose keys are its schema, not a collection of items.

    `_plain` bounds arbitrary dict payloads to MAX_ITEMS entries; a detail tool with more
    declared fields than that opts out so its last declared fields are not silently lost.
    """


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        items = list(value.items())
        if not isinstance(value, _ExplicitProjection):
            items = items[:MAX_ITEMS]
        return {str(k): _plain(v) for k, v in items}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in list(value)[:MAX_ITEMS]]
    if hasattr(value, "__table__"):
        return {column.name: _plain(getattr(value, column.name)) for column in value.__table__.columns}
    if hasattr(value, "__dict__"):
        return {str(k): _plain(v) for k, v in list(vars(value).items())[:MAX_ITEMS] if not str(k).startswith("_")}
    return value


def _search_customers(session, args: SearchArgs):
    def json_value(item):
        if isinstance(item, Enum):
            return item.value
        if isinstance(item, datetime):
            return item.isoformat()
        return item

    fields = ("id", "name", "state")
    rows = customers.search_customers(session, args.query, args.limit + args.offset)
    return [
        {field: json_value(getattr(row, field)) for field in fields}
        for row in rows[args.offset : args.offset + args.limit]
    ]


CONVERSATION_SUMMARY_PREVIEW_CHARS = 50
CONVERSATION_LIST_NAME_PREVIEW_CHARS = 40
CONVERSATION_DETAIL_SUMMARY_LIMIT = 2000


def _conversation_stamp(value):
    """Minute precision: a listing says how recent a conversation is, not its microseconds."""
    return value.strftime("%Y-%m-%dT%H:%M") if value is not None else None


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value



def _local_day_start(day: date, timezone_name: str) -> datetime:
    # ZoneInfo resolves the offset from the tz database per local date, so DST
    # transitions are handled: a nonexistent midnight maps to the transition instant
    # and an ambiguous midnight uses fold=0 (the first occurrence).
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(timezone_name)).astimezone(timezone.utc)


def _amount(value):
    return None if value is None else float(value)


def _search_conversations(session, args: QueryArgs):
    # The conversation service imports panel serializers; defer it to avoid
    # loading the panel router during assistant registry import.
    from app.services import conversations

    rows = conversations.list_conversations(session, args.query, args.limit + args.offset)
    # A header plus positional rows, not one object per conversation: the field names would cost more
    # than the data they label at twenty rows. `_plain` never sees these rows, so the item bound cannot
    # cut a conversation out silently, and no database column reaches the responder by accident.
    fields = [
        "id", "customer_name", "phone", "state", "summary", "last_message_at",
        "responsible_id", "version", "reply_window_open",
    ]
    page = rows[args.offset : args.offset + args.limit]
    open_by_conversation = conversations.reply_window_open_by_conversation(
        session, [conversation.id for conversation, _customer_name in page]
    )
    return {
        "fields": fields,
        "rows": [
            [
                conversation.id,
                _preview_text(customer_name, CONVERSATION_LIST_NAME_PREVIEW_CHARS),
                conversation.wa_phone,
                conversation.state.value,
                _preview_text(conversation.summary, CONVERSATION_SUMMARY_PREVIEW_CHARS),
                _conversation_stamp(conversation.last_message_at),
                getattr(conversation, "responsible_id", None),
                getattr(conversation, "version", None),
                open_by_conversation.get(conversation.id, False),
            ]
            for conversation, customer_name in page
        ],
    }


def _upcoming_appointments(session, args: AppointmentArgs, *, role: str | None = None, owner_id: int | None = None):
    now = datetime.now(timezone.utc)
    # Same inclusive window the range projection uses (from now until the end of
    # the 31st day after today, UTC), so a technician and an operator never
    # disagree about whether one appointment is upcoming.
    window_end = datetime.combine(now.date() + timedelta(days=31), time.min, tzinfo=timezone.utc)
    if role == UserRole.TECNICO.value:
        # D3: a technician reads only their own agenda. `technician_id` is a FK to
        # `users.id`, so the authenticated caller id is the technician id.
        if owner_id is None:
            raise ToolValidationError("technician appointments require the authenticated owner")
        appointments = [row[0] for row in scheduling.list_for_technician(session, owner_id)]
    else:
        appointments = [
            row[0]
            for row in scheduling.list_for_range(session, now.date(), now.date() + timedelta(days=30), "UTC")
        ]
    return [
        _appointment_projection(appointment)
        for appointment in appointments
        if appointment.starts_at is not None and now <= appointment.starts_at < window_end
    ][: args.limit]


def _appointment_projection(appointment):
    """An agenda row is what the turn needs to name a visit, not every column the table carries."""
    status = getattr(appointment, "status", None)
    return {
        "id": appointment.id,
        "service": getattr(appointment, "service", None),
        "starts_at": getattr(appointment, "starts_at", None),
        "ends_at": getattr(appointment, "ends_at", None),
        "status": getattr(status, "value", status),
        "technician_id": getattr(appointment, "technician_id", None),
        "customer_id": getattr(appointment, "customer_id", None),
        "case_id": getattr(appointment, "case_id", None),
    }


# Caps chosen by measurement: twenty worst-case rows stay inside the listing share of the evidence
# budget. The detail (amount, evaluation, ack, archive) belongs to cases.get, not to a listing.
CASE_LIST_SERVICE_PREVIEW_CHARS = 30
CASE_LIST_SUMMARY_PREVIEW_CHARS = 40
CASE_LIST_STATUS_PREVIEW_CHARS = 16
CASE_LIST_PRIORITY_PREVIEW_CHARS = 12


def _preview_text(value, limit: int):
    if value is None:
        return None
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


# One declaration owns the public field order and every row extractor, so the fields list and
# the positional row cannot drift apart silently.
CASE_LIST_COLUMN_SPECS = (
    ("id", lambda case: case.id),
    ("customer_id", lambda case: case.customer_id),
    ("conversation_id", lambda case: case.conversation_id),
    ("service", lambda case: _preview_text(case.service, CASE_LIST_SERVICE_PREVIEW_CHARS)),
    ("summary", lambda case: _preview_text(case.summary, CASE_LIST_SUMMARY_PREVIEW_CHARS)),
    ("status", lambda case: _preview_text(case.status, CASE_LIST_STATUS_PREVIEW_CHARS)),
    ("priority", lambda case: _preview_text(case.priority, CASE_LIST_PRIORITY_PREVIEW_CHARS)),
    ("emergency", lambda case: bool(case.emergency)),
    ("responsible_id", lambda case: case.responsible_id),
    ("created_at", lambda case: _conversation_stamp(case.created_at)),
    ("closed_at", lambda case: _conversation_stamp(case.closed_at)),
)
CASE_LIST_FIELDS = tuple(name for name, _extract in CASE_LIST_COLUMN_SPECS)


def _case_list_row(case) -> list:
    """Explicit listing projection: only these fields can ever leave the tool."""
    return [extract(case) for _name, extract in CASE_LIST_COLUMN_SPECS]


def _open_cases(session, args: CasesArgs):
    return {
        "fields": list(CASE_LIST_FIELDS),
        "rows": [
            _case_list_row(case)
            for case, _customer in cases.list_open_cases(session, args.limit)
        ][: args.limit],
    }


def _customer_projection(customer) -> dict:
    state = getattr(customer, "state", None)
    archived_at = getattr(customer, "archived_at", None)
    return {
        "id": customer.id,
        "name": customer.name,
        "phone_e164": customer.phone_e164,
        "state": state.value if isinstance(state, Enum) else state,
        "consent_status": customer.consent_status,
        "email": customer.email,
        "comuna": customer.comuna,
        "address": customer.address,
        "archived_at": archived_at.isoformat() if isinstance(archived_at, datetime) else archived_at,
    }


_CUSTOMER_PROFILE_FIELDS = ("name", "email", "comuna", "address")
_CUSTOMER_WRITE_SNAPSHOT_FIELDS = (
    "id", "phone_e164", "name", "email", "comuna", "address",
    "state", "archived_at", "merged_into_customer_id",
)
_CUSTOMER_STATE_SNAPSHOT_FIELDS = (
    "id", "state", "archived_at", "merged_into_customer_id",
)
_CUSTOMER_ARCHIVE_SNAPSHOT_FIELDS = ("id", "archived_at")
_CUSTOMER_RESOLUTION_FIELDS = ("survivor_id", "loser_id")
_CUSTOMER_STATE_REQUIRED_FIELDS = ("id", "archived", "state")
_CLOSED_CUSTOMER_STATE_VALUES = frozenset(
    state.value for state in customers.CLOSED_CUSTOMER_STATES
)
_OPEN_WORK_SNAPSHOT_FIELDS = ("open_cases", "booked_visits", "has_open_work")
ARCHIVED_PROPOSAL_MESSAGE = (
    "customer {customer_id} is archived; unarchive it explicitly and request a new "
    "proposal before {operation}"
)


def _customer_state_value(customer):
    state = getattr(customer, "state", None)
    return state.value if isinstance(state, Enum) else state


def _customer_write_snapshot(customer) -> dict:
    return {
        "id": customer.id,
        "phone_e164": customer.phone_e164,
        "name": customer.name,
        "email": customer.email,
        "comuna": customer.comuna,
        "address": customer.address,
        "state": _customer_state_value(customer),
        "archived_at": _iso(customer.archived_at),
        "merged_into_customer_id": customer.merged_into_customer_id,
    }


def _customer_state_snapshot(customer) -> dict:
    return {
        "id": customer.id,
        "state": _customer_state_value(customer),
        "archived_at": _iso(customer.archived_at),
        "merged_into_customer_id": customer.merged_into_customer_id,
    }


def _customer_archive_snapshot(customer) -> dict:
    return {"id": customer.id, "archived_at": _iso(customer.archived_at)}


def _customer_write_state_snapshot(customer) -> dict:
    return {
        "id": customer.id,
        "archived": customer.archived_at is not None,
        "state": _customer_state_value(customer),
    }


def _valid_customer_write_state_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_CUSTOMER_STATE_REQUIRED_FIELDS):
        return False
    if type(snapshot["id"]) is not int or type(snapshot["archived"]) is not bool:
        return False
    return isinstance(snapshot["state"], str) and snapshot["state"] in {
        state.value for state in customers.CustomerState
    }


def _valid_open_work_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_OPEN_WORK_SNAPSHOT_FIELDS):
        return False
    if type(snapshot["has_open_work"]) is not bool:
        return False
    return isinstance(snapshot["open_cases"], list) and isinstance(snapshot["booked_visits"], list)


def _archived_proposal_error(customer, operation: str) -> ToolValidationError:
    return ToolValidationError(
        ARCHIVED_PROPOSAL_MESSAGE.format(customer_id=customer.id, operation=operation)
    )


def _new_cycle_message(state: str, action: str) -> str:
    return (
        f"El cliente está {state}. Para {action} se iniciará un nuevo ciclo de atención. "
        "¿Confirmás ambas acciones?"
    )


def _merge_actor_username(actor) -> str:
    username = actor.get("username") if isinstance(actor, dict) else getattr(actor, "username", None)
    return username if isinstance(username, str) and username.strip() else "assistant"


def _valid_customer_write_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_CUSTOMER_WRITE_SNAPSHOT_FIELDS):
        return False
    if type(snapshot["id"]) is not int or not isinstance(snapshot["phone_e164"], str):
        return False
    if not isinstance(snapshot["state"], str):
        return False
    for field in _CUSTOMER_PROFILE_FIELDS:
        if snapshot[field] is not None and not isinstance(snapshot[field], str):
            return False
    if snapshot["archived_at"] is not None and not isinstance(snapshot["archived_at"], str):
        return False
    merged = snapshot["merged_into_customer_id"]
    return merged is None or type(merged) is int


def _valid_customer_state_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_CUSTOMER_STATE_SNAPSHOT_FIELDS):
        return False
    if type(snapshot["id"]) is not int or not isinstance(snapshot["state"], str):
        return False
    if snapshot["archived_at"] is not None and not isinstance(snapshot["archived_at"], str):
        return False
    merged = snapshot["merged_into_customer_id"]
    return merged is None or type(merged) is int


def _valid_customer_archive_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_CUSTOMER_ARCHIVE_SNAPSHOT_FIELDS):
        return False
    return type(snapshot["id"]) is int and (
        snapshot["archived_at"] is None or isinstance(snapshot["archived_at"], str)
    )


def _execution_preconditions(execution_context):
    if not isinstance(execution_context, dict):
        return None
    preconditions = execution_context.get("preconditions")
    return preconditions if isinstance(preconditions, dict) else None


def _approved_customers_create_snapshot(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not isinstance(preconditions, dict) or set(preconditions) != {
        "phone_e164", "existing_customer_id"
    }:
        raise ToolValidationError("approval preconditions are required")
    phone = preconditions.get("phone_e164")
    if (
        not isinstance(phone, str)
        or not phone.strip()
        or preconditions.get("existing_customer_id") is not None
    ):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_customers_update_snapshot(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    snapshot = preconditions.get("customer") if isinstance(preconditions, dict) else None
    if (
        not isinstance(preconditions, dict)
        or set(preconditions) != {"customer"}
        or not _valid_customer_write_snapshot(snapshot)
    ):
        raise ToolValidationError("approval preconditions are required")
    return snapshot


def _approved_customers_set_state_snapshot(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not isinstance(preconditions, dict) or set(preconditions) != {
        "customer", "unresolved_work"
    }:
        raise ToolValidationError("approval preconditions are required")
    customer = preconditions.get("customer")
    work = preconditions.get("unresolved_work")
    if (
        not _valid_customer_state_snapshot(customer)
        or not isinstance(work, dict)
        or set(work) != {"open_cases", "booked_visits"}
        or type(work.get("open_cases")) is not bool
        or type(work.get("booked_visits")) is not bool
    ):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_customers_archive_snapshot(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    snapshot = preconditions.get("customer") if isinstance(preconditions, dict) else None
    if (
        not isinstance(preconditions, dict)
        or set(preconditions) != {"customer"}
        or not _valid_customer_archive_snapshot(snapshot)
    ):
        raise ToolValidationError("approval preconditions are required")
    return snapshot


def _approved_customers_merge_snapshot(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not isinstance(preconditions, dict):
        raise ToolValidationError("approval preconditions are required")
    keys = set(preconditions)
    legacy_keys = {"first", "second", "resolution"}
    current_keys = legacy_keys | {"survivor", "incoming_open_work"}
    if keys not in (legacy_keys, current_keys):
        raise ToolValidationError("approval preconditions are required")
    first = preconditions.get("first")
    second = preconditions.get("second")
    resolution = preconditions.get("resolution")
    if (
        not _valid_customer_write_snapshot(first)
        or not _valid_customer_write_snapshot(second)
        or not isinstance(resolution, dict)
        or set(resolution) != set(_CUSTOMER_RESOLUTION_FIELDS)
        or type(resolution.get("survivor_id")) is not int
        or type(resolution.get("loser_id")) is not int
        or resolution["survivor_id"] == resolution["loser_id"]
    ):
        raise ToolValidationError("approval preconditions are required")
    if keys == current_keys and (
        not _valid_customer_write_state_snapshot(preconditions.get("survivor"))
        or not _valid_open_work_snapshot(preconditions.get("incoming_open_work"))
    ):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _lock_customer_for_write(session, customer_id: int):
    if callable(getattr(session, "scalar", None)):
        return customers.lock_customer(session, customer_id)
    return session.get(Customer, customer_id)


def _lock_customers_for_write(session, first_id: int, second_id: int):
    if callable(getattr(session, "scalar", None)):
        locked = customers.lock_customers(session, (first_id, second_id))
        return locked.get(first_id), locked.get(second_id)
    return session.get(Customer, first_id), session.get(Customer, second_id)


def _customer_id_by_phone_for_write(session, phone_e164: str):
    if not callable(getattr(session, "scalar", None)):
        return None
    from sqlalchemy import select

    return session.scalar(
        select(Customer.id)
        .where(Customer.phone_e164 == phone_e164)
        .with_for_update()
    )


def _customer_unresolved_work_for_write(session, customer_id: int) -> dict:
    if not callable(getattr(session, "scalar", None)):
        return {"open_cases": False, "booked_visits": False}
    return customers.customer_unresolved_work(session, customer_id)


def _create_customer(session, args: CustomerCreateArgs, *, actor=None, execution_context=None):
    approved = _approved_customers_create_snapshot(execution_context)
    phone_e164 = customers.normalize_phone_e164(args.phone)
    if not phone_e164:
        raise ToolValidationError("phone cannot be normalized to E.164")
    if phone_e164 != approved["phone_e164"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    if _customer_id_by_phone_for_write(session, phone_e164) is not None:
        raise ToolValidationError("preconditions are no longer satisfied")
    try:
        with _handler_savepoint(session):
            customer = customers.create_customer(
                session,
                args.phone,
                name=args.name,
                email=args.email,
                comuna=args.comuna,
                address=args.address,
                actor="assistant",
            )
    except (customers.PhoneAlreadyExists, IntegrityError) as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    return _customer_projection(customer)


def _update_customer(session, args: CustomerUpdateArgs, *, actor=None, execution_context=None):
    from app.services.audit import record_audit

    approved = _approved_customers_update_snapshot(execution_context)
    customer = _lock_customer_for_write(session, args.customer_id)
    if customer is None or _customer_write_snapshot(customer) != approved:
        raise ToolValidationError("preconditions are no longer satisfied")
    provided = args.model_fields_set
    changes = {
        field: getattr(args, field)
        for field in _CUSTOMER_PROFILE_FIELDS
        if field in provided
    }
    if any(value is not None and not value.strip() for value in changes.values()):
        raise ToolValidationError("profile fields cannot be empty")
    before = {
        field: getattr(customer, field)
        for field, value in changes.items()
        if value is not None and getattr(customer, field) != value
    }
    after = {field: changes[field] for field in before}
    if changes:
        customers.update_captured_data(session, customer, **changes)
    if before:
        record_audit(
            session,
            actor="assistant",
            action="customer.profile_updated",
            entity="customer",
            entity_id=str(customer.id),
            before=before,
            after=after,
        )
    if hasattr(session, "flush"):
        session.flush()
    return _customer_projection(customer)


def _customer_or_validation_error(session, customer_id: int):
    customer = session.get(customers.Customer, customer_id)
    if customer is None:
        raise ToolValidationError("customer not found")
    return customer


def _set_customer_state(session, args: CustomerSetStateArgs, *, actor=None, execution_context=None):
    approved = _approved_customers_set_state_snapshot(execution_context)
    customer = _lock_customer_for_write(session, args.customer_id)
    if customer is None or _customer_state_snapshot(customer) != approved["customer"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    if _customer_unresolved_work_for_write(session, customer.id) != approved["unresolved_work"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    try:
        customers.set_customer_state(
            session,
            customer,
            CustomerState(args.state),
            actor="assistant",
            reason=args.reason,
        )
    except (customers.InvalidStateTransition, ValueError) as exc:
        raise ToolValidationError(str(exc)) from exc
    if hasattr(session, "flush"):
        session.flush()
    state = customer.state
    return {
        "customer_id": customer.id,
        "state": state.value if isinstance(state, Enum) else state,
    }


def _archive_customer(session, args: CustomerIdArgs, *, actor=None, execution_context=None):
    approved = _approved_customers_archive_snapshot(execution_context)
    customer = _lock_customer_for_write(session, args.customer_id)
    if customer is None or _customer_archive_snapshot(customer) != approved:
        raise ToolValidationError("preconditions are no longer satisfied")
    try:
        customers.archive_customer(session, customer, actor="assistant")
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    if hasattr(session, "flush"):
        session.flush()
    return {"customer_id": customer.id, "archived_at": _customer_projection(customer)["archived_at"]}


def _unarchive_customer(session, args: CustomerIdArgs, *, actor=None, execution_context=None):
    approved = _approved_customers_archive_snapshot(execution_context)
    customer = _lock_customer_for_write(session, args.customer_id)
    if customer is None or _customer_archive_snapshot(customer) != approved:
        raise ToolValidationError("preconditions are no longer satisfied")
    try:
        customers.unarchive_customer(session, customer, actor="assistant")
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    if hasattr(session, "flush"):
        session.flush()
    return {"customer_id": customer.id, "archived_at": _customer_projection(customer)["archived_at"]}


def _merge_preview_customer(session, args: CustomerMergeArgs):
    first = _customer_or_validation_error(session, args.customer_id)
    second = _customer_or_validation_error(session, args.other_customer_id)
    try:
        return customers.preview_customer_merge(session, first, second)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc


def _merge_customer(session, args: CustomerMergeArgs, *, actor=None, execution_context=None):
    approved = _approved_customers_merge_snapshot(execution_context)
    resolution = approved["resolution"]
    if (
        approved["first"]["id"] != args.customer_id
        or approved["second"]["id"] != args.other_customer_id
        or {resolution["survivor_id"], resolution["loser_id"]}
        != {args.customer_id, args.other_customer_id}
    ):
        raise ToolValidationError("preconditions are no longer satisfied")
    first, second = _lock_customers_for_write(session, args.customer_id, args.other_customer_id)
    if first is None or second is None:
        raise ToolValidationError("preconditions are no longer satisfied")
    if (
        _customer_write_snapshot(first) != approved["first"]
        or _customer_write_snapshot(second) != approved["second"]
    ):
        raise ToolValidationError("preconditions are no longer satisfied")
    authorization = None
    if "incoming_open_work" in approved:
        survivor_id = resolution["survivor_id"]
        survivor = first if survivor_id == first.id else second
        loser = second if survivor.id == first.id else first
        if _customer_write_state_snapshot(survivor) != approved["survivor"]:
            raise ToolValidationError("preconditions are no longer satisfied")
        if not callable(getattr(session, "execute", None)):
            raise ToolValidationError("preconditions are no longer satisfied")
        current_open_work = customers._open_work_fingerprint(session, loser.id)
        if current_open_work != approved["incoming_open_work"]:
            raise ToolValidationError("preconditions are no longer satisfied")
        if survivor.archived_at is not None:
            raise _archived_proposal_error(survivor, "customers.merge")
        state_value = _customer_state_value(survivor)
        if state_value in _CLOSED_CUSTOMER_STATE_VALUES and current_open_work["has_open_work"]:
            authorization = customers.NewCycleAuthorization(
                expected_state=survivor.state,
                actor=_merge_actor_username(actor),
                channel="assistant_approval",
                reason="assistant_approved_merge_new_cycle",
                operation="assistant.customers.merge",
                approved_customer_id=survivor.id,
            )
    try:
        preview = customers.preview_customer_merge(session, first, second)
        if (
            preview["survivor_id"] != resolution["survivor_id"]
            or preview["loser_id"] != resolution["loser_id"]
        ):
            raise ToolValidationError("preconditions are no longer satisfied")
        merge_kwargs = {
            "actor": "assistant",
            "expected_survivor_id": resolution["survivor_id"],
        }
        if authorization is not None:
            merge_kwargs["new_cycle"] = authorization
            merge_kwargs["operation"] = authorization.operation
        survivor = customers.merge_customers(session, first, second, **merge_kwargs)
    except ToolValidationError:
        raise
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    if hasattr(session, "flush"):
        session.flush()
    return {"survivor": _customer_projection(survivor), "moved": preview["moved"]}


OPERATIONAL_HISTORY_SERVICE_PREVIEW_CHARS = 16
OPERATIONAL_HISTORY_SUMMARY_PREVIEW_CHARS = 24
OPERATIONAL_HISTORY_STATUS_PREVIEW_CHARS = 16
OPERATIONAL_HISTORY_PRIORITY_PREVIEW_CHARS = 12
OPERATIONAL_HISTORY_TIMEZONE_PREVIEW_CHARS = 16
OPERATIONAL_HISTORY_SECTION_LIMIT = 8


def _operational_history(session, args: OperationalHistoryArgs):
    fetched_cases = cases.list_cases_for_customer(session, args.customer_id, args.limit + 1)
    fetched_appointments = scheduling.list_for_customer(session, args.customer_id)
    section_limit = min(args.limit, OPERATIONAL_HISTORY_SECTION_LIMIT)
    case_rows, appointment_rows = fetched_cases[:section_limit], fetched_appointments[:section_limit]
    cases_rows = [
        {
            "id": case.id,
            "service": _preview_text(case.service, OPERATIONAL_HISTORY_SERVICE_PREVIEW_CHARS),
            "priority": _preview_text(case.priority, OPERATIONAL_HISTORY_PRIORITY_PREVIEW_CHARS),
            "status": _preview_text(case.status, OPERATIONAL_HISTORY_STATUS_PREVIEW_CHARS),
            "summary": _preview_text(case.summary, OPERATIONAL_HISTORY_SUMMARY_PREVIEW_CHARS),
            "created_at": _iso(case.created_at),
            "closed_at": _iso(case.closed_at),
            "amount": _amount(getattr(case, "amount", None)),
            "archived_at": _iso(getattr(case, "archived_at", None)),
            "responsible_id": getattr(case, "responsible_id", None),
        }
        for case in case_rows
    ]
    appointment_values = [
        {
            "id": appointment.id,
            "service": _preview_text(getattr(appointment, "service", None), OPERATIONAL_HISTORY_SERVICE_PREVIEW_CHARS),
            "status": _preview_text(
                appointment.status.value
                if isinstance(getattr(appointment, "status", None), Enum)
                else getattr(appointment, "status", None),
                OPERATIONAL_HISTORY_STATUS_PREVIEW_CHARS,
            ),
            "starts_at": _iso(getattr(appointment, "starts_at", None)),
            "ends_at": _iso(getattr(appointment, "ends_at", None)),
            "local_start": _iso(getattr(appointment, "local_start", None)),
            "timezone": _preview_text(getattr(appointment, "timezone", None), OPERATIONAL_HISTORY_TIMEZONE_PREVIEW_CHARS),
        }
        for appointment in appointment_rows
    ]
    return {
        "cases": cases_rows,
        "appointments": appointment_values,
        "has_more": {
            "cases": len(fetched_cases) > len(case_rows),
            "appointments": len(fetched_appointments) > len(appointment_rows),
        },
    }
CASE_DETAIL_SUMMARY_LIMIT = 6000
FAILED_MESSAGE_TEXT_PREVIEW_CHARS = 48
FAILED_MESSAGE_ERROR_PREVIEW_CHARS = 30
FAILED_MESSAGE_FIELDS = (
    "id", "conversation_id", "customer_id", "msg_type", "text",
    "delivery_status", "delivery_error", "delivery_attempts", "attempt_at", "retryable",
)
ASSIGNABLE_USERNAME_PREVIEW_CHARS = 40
ASSIGNABLE_NAME_PREVIEW_CHARS = 60


def _conversation_detail_projection(session, conversation):
    from app.services import conversations

    customer = session.get(customers.Customer, conversation.customer_id)
    window = conversations.reply_window(session, conversation)
    return _ExplicitProjection({
        "id": conversation.id,
        "customer_id": conversation.customer_id,
        "customer_name": customer.name if customer is not None else None,
        "wa_phone": conversation.wa_phone,
        "state": conversation.state.value,
        "responsible_id": conversation.responsible_id,
        "version": conversation.version,
        "summary": _preview_text(conversation.summary, CONVERSATION_DETAIL_SUMMARY_LIMIT),
        "reply_window": {
            "open": window["open"],
            "latest_inbound_id": window["latest_inbound_id"],
            "latest_inbound_at": _iso(window["latest_inbound_at"]),
            "expires_at": _iso(window["expires_at"]),
        },
        "last_message_at": _iso(conversation.last_message_at),
        "created_at": _iso(conversation.created_at),
        "closed_at": _iso(conversation.closed_at),
    })


def _get_conversation(session, args: ConversationGetArgs):
    from app.services import conversations

    conversation = conversations.get_conversation(session, args.conversation_id)
    if conversation is None:
        raise ToolValidationError("conversation not found")
    return _conversation_detail_projection(session, conversation)


def _failed_messages(session, args: FailedMessagesArgs):
    from app.services import conversations

    timezone_name = get_hours_timezone(session)
    now = datetime.now(timezone.utc)
    attempt_from = None
    attempt_to = None
    if args.date_from is not None or args.date_to is not None:
        if args.date_from is not None:
            attempt_from = _local_day_start(args.date_from, timezone_name)
        if args.date_to is not None:
            attempt_to = _local_day_start(args.date_to + timedelta(days=1), timezone_name)
    elif args.since_hours is not None:
        attempt_from = now - timedelta(hours=args.since_hours)
    rows = conversations.list_failed_messages(
        session,
        conversation_id=args.conversation_id,
        customer_id=args.customer_id,
        attempt_from=attempt_from,
        attempt_to=attempt_to,
        limit=args.limit + 1,
    )
    has_more = len(rows) > args.limit
    rows = rows[: args.limit]
    projected_rows = []
    for message, conversation in rows:
        verdict = conversations.retry_eligibility_for_message(
            session,
            message,
            conversation,
            consumer="assistant",
            now=now,
        )
        projected_rows.append([
            message.id,
            message.conversation_id,
            conversation.customer_id,
            message.msg_type.value,
            _preview_text(message.text, FAILED_MESSAGE_TEXT_PREVIEW_CHARS),
            message.delivery_status.value,
            _preview_text(message.delivery_error, FAILED_MESSAGE_ERROR_PREVIEW_CHARS),
            message.delivery_attempts,
            _conversation_stamp(message.last_attempt_at or message.created_at),
            verdict.eligible,
        ])
    return {
        "timezone": timezone_name,
        "fields": list(FAILED_MESSAGE_FIELDS),
        "rows": projected_rows,
        "has_more": has_more,
    }


def _case_detail_projection(case):
    return _ExplicitProjection({
        "id": case.id,
        "customer_id": case.customer_id,
        "conversation_id": case.conversation_id,
        "origin_case_id": case.origin_case_id,
        "service": case.service,
        "summary": _preview_text(case.summary, CASE_DETAIL_SUMMARY_LIMIT),
        "amount": _amount(case.amount),
        "status": case.status,
        "priority": case.priority,
        "emergency": bool(case.emergency),
        "responsible_id": case.responsible_id,
        "created_at": _iso(case.created_at),
        "escalated_at": _iso(case.escalated_at),
        "closed_at": _iso(case.closed_at),
        "evaluation_started_at": _iso(case.evaluation_started_at),
        "evaluation_started_by": case.evaluation_started_by,
        "archived_at": _iso(case.archived_at),
        "notified_at": _iso(case.notified_at),
        "acknowledged_at": _iso(case.acknowledged_at),
        "ack_by": case.ack_by,
        "reminder_count": case.reminder_count,
    })


def _get_case(session, args: CaseGetArgs):
    case = cases.get_case(session, args.case_id)
    if case is None:
        raise ToolValidationError("case not found")
    return _case_detail_projection(case)


def _require_case_write_actor(actor) -> str:
    username = actor.get("username") if isinstance(actor, dict) else getattr(actor, "username", None)
    if not isinstance(username, str) or not username.strip():
        raise ToolValidationError("authenticated actor required")
    return username


def _approved_case_snapshot(execution_context) -> dict:
    preconditions = (
        execution_context.get("preconditions") if isinstance(execution_context, dict) else None
    )
    snapshot = preconditions.get("case") if isinstance(preconditions, dict) else None
    if not isinstance(snapshot, dict) or type(snapshot.get("id")) is not int:
        raise ToolValidationError("approval preconditions are required")
    return snapshot


def _approved_customer_snapshot(execution_context) -> dict:
    preconditions = (
        execution_context.get("preconditions") if isinstance(execution_context, dict) else None
    )
    snapshot = preconditions.get("customer") if isinstance(preconditions, dict) else None
    if not _valid_customer_write_state_snapshot(snapshot):
        raise ToolValidationError("approval preconditions are required")
    return snapshot


def _approved_responsible_target(execution_context) -> dict | None:
    preconditions = (
        execution_context.get("preconditions") if isinstance(execution_context, dict) else None
    )
    if not isinstance(preconditions, dict) or "responsible_target" not in preconditions:
        return None
    target = preconditions.get("responsible_target")
    if not isinstance(target, dict) or type(target.get("id")) is not int:
        raise ToolValidationError("approval preconditions are required")
    return target


def _case_for_write(session, case_id: int, approved_snapshot: dict):
    """Lock the case row and revalidate the approved snapshot against current data."""
    case = cases.lock_case(session, case_id)
    if case is None:
        raise ToolValidationError("case not found")
    if _case_snapshot(case) != approved_snapshot:
        raise ToolValidationError("preconditions are no longer satisfied")
    return case


def _locked_case_with_customer(session, case_id: int, approved_snapshot: dict):
    """Lock the owning customer before the case (global order) and revalidate the case."""
    current = cases.get_current_case(session, case_id)
    if current is None:
        raise ToolValidationError("case not found")
    customer = cases.lock_customer(session, current.customer_id)
    case = cases.lock_case(session, case_id)
    if case is None:
        raise ToolValidationError("case not found")
    if customer is None or case.customer_id != customer.id:
        # A concurrent customer merge moved the case after the peek: refuse without effects.
        raise ToolValidationError("preconditions are no longer satisfied")
    if _case_snapshot(case) != approved_snapshot:
        raise ToolValidationError("preconditions are no longer satisfied")
    return case


def _create_case(session, args: CaseCreateArgs, *, actor=None, execution_context=None):
    username = _require_case_write_actor(actor)
    approved_customer = _approved_customer_snapshot(execution_context)
    customer = cases.lock_customer(session, args.customer_id)
    if customer is None:
        raise ToolValidationError("customer not found")
    if _customer_write_state_snapshot(customer) != approved_customer:
        raise ToolValidationError("preconditions are no longer satisfied")
    if customer.archived_at is not None:
        raise _archived_proposal_error(customer, "cases.create")
    authorization = None
    if customer.state in customers.CLOSED_CUSTOMER_STATES:
        authorization = customers.NewCycleAuthorization(
            expected_state=customer.state,
            actor=username,
            channel="assistant_approval",
            reason="assistant_approved_new_cycle",
            operation="assistant.cases.create",
            approved_customer_id=customer.id,
        )
    try:
        case = cases.create_manual_case(
            session,
            args.customer_id,
            args.service,
            summary=args.summary,
            amount=args.amount,
            actor=username,
            operation=authorization.operation if authorization is not None else "assistant.cases.create",
            new_cycle=authorization,
        )
    except (
        customers.CustomerArchivedError,
        customers.NewCycleConfirmationRequired,
        customers.NewCycleAuthorizationInvalid,
    ) as exc:
        raise ToolValidationError(str(exc)) from exc
    except cases.CaseValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    session.flush()
    return _case_detail_projection(case)


def _update_case_reopens(args: CaseUpdateArgs, approved_snapshot: dict) -> bool:
    provided = args.model_fields_set
    return (
        "status" in provided
        and args.status is not None
        and args.status not in cases.CLOSING_CASE_STATUSES
        and approved_snapshot.get("status") in cases.CLOSING_CASE_STATUSES
    )


def _update_case_recalculates_customer(args: CaseUpdateArgs, approved_snapshot: dict) -> bool:
    """Whether the approved update reaches `customers` through the closing-status recalc."""
    provided = args.model_fields_set
    writes_fields = (
        ("status" in provided and args.status is not None)
        or "responsible_id" in provided
        or "amount" in provided
    )
    if not writes_fields:
        return False
    resulting_status = (
        args.status
        if "status" in provided and args.status is not None
        else approved_snapshot.get("status")
    )
    # `cases.update_case` recalculates the customer state for every canonical closing status
    # and when reopening a closing case back into open work.
    return (
        resulting_status in cases.CLOSING_CASE_STATUSES
        or _update_case_reopens(args, approved_snapshot)
    )


def _update_case_tool(session, args: CaseUpdateArgs, *, actor=None, execution_context=None):
    username = _require_case_write_actor(actor)
    approved_case = _approved_case_snapshot(execution_context)
    approved_target = _approved_responsible_target(execution_context)
    reopening = _update_case_reopens(args, approved_case)
    # The closing-status recalculation writes the customer row, so that path takes the
    # customer lock first and keeps the global customer -> case order `merge_customers` uses.
    if _update_case_recalculates_customer(args, approved_case):
        case = _locked_case_with_customer(session, args.case_id, approved_case)
    else:
        case = _case_for_write(session, args.case_id, approved_case)
    authorization = None
    if reopening:
        approved_customer = _approved_customer_snapshot(execution_context)
        customer = session.get(Customer, case.customer_id)
        if customer is None or _customer_write_state_snapshot(customer) != approved_customer:
            raise ToolValidationError("preconditions are no longer satisfied")
        if customer.archived_at is not None:
            raise _archived_proposal_error(customer, "cases.update")
        if customer.state in customers.CLOSED_CUSTOMER_STATES:
            authorization = customers.NewCycleAuthorization(
                expected_state=customer.state,
                actor=username,
                channel="assistant_approval",
                reason="assistant_approved_new_cycle",
                operation="assistant.cases.update",
                approved_customer_id=customer.id,
            )
    provided = args.model_fields_set
    try:
        status_value = None
        if "status" in provided and args.status is not None:
            status_value = cases.validate_case_status(args.status)
        responsible = cases._UNSET
        if "responsible_id" in provided:
            if args.responsible_id is None:
                responsible = None
            else:
                target = cases.current_case_responsible(
                    session, args.responsible_id, actor=actor
                )
                if (
                    approved_target is not None
                    and _responsible_target_snapshot(target) != approved_target
                ):
                    raise ToolValidationError("preconditions are no longer satisfied")
                responsible = args.responsible_id
        amount = cases._UNSET
        if "amount" in provided:
            amount = cases.validate_case_amount(args.amount)
    except cases.CaseValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    updates: dict = {}
    if status_value is not None:
        updates["status"] = status_value
    if responsible is not cases._UNSET:
        updates["responsible_id"] = responsible
    if amount is not cases._UNSET:
        updates["amount"] = amount
    if updates:
        try:
            if reopening:
                # Only the provided fields reach the service: an omitted status is never sent as
                # None, so the domain contract cannot read it as a value to write.
                cases.update_case(
                    session,
                    case,
                    actor=username,
                    new_cycle=authorization,
                    operation="assistant.cases.update",
                    _already_locked=True,
                    **updates,
                )
            else:
                cases.update_case(
                    session, case, actor=username, _already_locked=True, **updates
                )
        except (
            customers.CustomerArchivedError,
            customers.NewCycleConfirmationRequired,
            customers.NewCycleAuthorizationInvalid,
        ) as exc:
            raise ToolValidationError(str(exc)) from exc
        except cases.CaseValidationError as exc:
            raise ToolValidationError(str(exc)) from exc
    if "priority" in provided:
        cases.set_case_priority(session, case, args.priority, actor=username)
    session.flush()
    return _case_detail_projection(case)


def _archive_case_tool(session, args: CaseGetArgs, *, actor=None, execution_context=None):
    username = _require_case_write_actor(actor)
    case = _case_for_write(session, args.case_id, _approved_case_snapshot(execution_context))
    try:
        cases.assert_case_archivable(case)
        cases.archive_case(session, case, actor=username)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    session.flush()
    return _case_detail_projection(case)


def _unarchive_case_tool(session, args: CaseGetArgs, *, actor=None, execution_context=None):
    username = _require_case_write_actor(actor)
    case = _case_for_write(session, args.case_id, _approved_case_snapshot(execution_context))
    try:
        cases.assert_case_unarchivable(case)
        cases.unarchive_case(session, case, actor=username)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    session.flush()
    return _case_detail_projection(case)


def _ack_case_tool(session, args: CaseGetArgs, *, actor=None, execution_context=None):
    username = _require_case_write_actor(actor)
    case = _case_for_write(session, args.case_id, _approved_case_snapshot(execution_context))
    try:
        cases.assert_case_acknowledgeable(case)
        acknowledged = notify.acknowledge_case(session, case, actor=username)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    if not acknowledged:
        raise ToolValidationError("case cannot be acknowledged")
    session.flush()
    return _case_detail_projection(case)


def _start_evaluation_tool(session, args: CaseGetArgs, *, actor=None, execution_context=None):
    username = _require_case_write_actor(actor)
    # Starting evaluation recalculates the customer state: lock the customer before the case.
    case = _locked_case_with_customer(
        session, args.case_id, _approved_case_snapshot(execution_context)
    )
    try:
        cases.assert_case_evaluation_startable(case)
        cases.start_case_evaluation(session, case, actor=username)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    session.flush()
    return _case_detail_projection(case)


def _provider_actor_user(session, actor):
    if isinstance(actor, dict):
        actor_id = actor.get("id")
        if isinstance(actor_id, int) and not isinstance(actor_id, bool) and actor_id > 0:
            return session.get(User, actor_id)
        return None
    return actor


def _responsible_target_snapshot(user) -> dict:
    role = user.role.value if isinstance(user.role, Enum) else user.role
    return {
        "id": user.id,
        "username": user.username,
        "role": role,
        "active": True,
    }


def _case_snapshot(case) -> dict:
    return {
        "id": case.id,
        "customer_id": case.customer_id,
        "conversation_id": case.conversation_id,
        "status": case.status,
        "priority": case.priority,
        "emergency": bool(case.emergency),
        "responsible_id": case.responsible_id,
        "amount": _amount(case.amount),
        "closed_at": _iso(case.closed_at),
        "escalated_at": _iso(case.escalated_at),
        "evaluation_started_at": _iso(case.evaluation_started_at),
        "evaluation_started_by": case.evaluation_started_by,
        "archived_at": _iso(case.archived_at),
        "acknowledged_at": _iso(case.acknowledged_at),
        "ack_by": case.ack_by,
    }


def _provider_case(session, arguments: dict):
    case = cases.get_case(session, arguments.get("case_id"))
    if case is None:
        raise ToolValidationError("case not found")
    return case


def _provider_session_available(session) -> bool:
    return callable(getattr(session, "get", None))


def _cases_create_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    customer = session.get(Customer, arguments.get("customer_id"))
    if customer is None:
        raise ToolValidationError("customer not found")
    if customer.archived_at is not None:
        raise _archived_proposal_error(customer, "cases.create")
    state = _customer_state_value(customer)
    new_cycle = state in _CLOSED_CUSTOMER_STATE_VALUES
    return {
        "preconditions": {"customer": _customer_write_state_snapshot(customer)},
        "effects": {
            "entity": "case",
            "operation": "create",
            "new_cycle": new_cycle,
            "new_cycle_message": (
                _new_cycle_message(state, "crear este caso") if new_cycle else None
            ),
        },
        "recipient": None,
    }


def _cases_update_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    case = _provider_case(session, arguments)
    preconditions = {"case": _case_snapshot(case)}
    fields = sorted(
        field
        for field in ("status", "priority", "responsible_id", "amount")
        if field in arguments
    )
    actor_user = _provider_actor_user(session, actor)
    try:
        if "status" in arguments and arguments["status"] is not None:
            cases.validate_case_status(arguments["status"])
        if "priority" in arguments and arguments["priority"] is not None:
            cases.validate_case_priority(arguments["priority"])
        if "amount" in arguments:
            cases.validate_case_amount(arguments["amount"])
        if "responsible_id" in arguments:
            responsible_id = arguments["responsible_id"]
            cases.validate_case_responsible(session, responsible_id, actor=actor_user)
            if responsible_id is not None:
                target = users.eligible_responsible_user(
                    session, domain="cases", user_id=responsible_id, actor=actor_user
                )
                if target is None:
                    raise cases.CaseValidationError("responsible user is not eligible for cases")
                preconditions["responsible_target"] = _responsible_target_snapshot(target)
    except cases.CaseValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    status_value = arguments.get("status")
    reopening = (
        status_value is not None
        and status_value not in cases.CLOSING_CASE_STATUSES
        and case.status in cases.CLOSING_CASE_STATUSES
    )
    if reopening:
        customer = session.get(Customer, case.customer_id)
        if customer is None:
            raise ToolValidationError("customer not found")
        if customer.archived_at is not None:
            raise _archived_proposal_error(customer, "cases.update")
        preconditions["customer"] = _customer_write_state_snapshot(customer)
        state = _customer_state_value(customer)
        new_cycle = state in _CLOSED_CUSTOMER_STATE_VALUES
        effects = {
            "entity": "case",
            "operation": "update",
            "fields": fields,
            "reopen": True,
            "new_cycle": new_cycle,
            "new_cycle_message": (
                _new_cycle_message(state, "reabrir este caso") if new_cycle else None
            ),
        }
    else:
        effects = {"entity": "case", "operation": "update", "fields": fields}
    return {
        "preconditions": preconditions,
        "effects": effects,
        "recipient": None,
    }


def _guarded_case_context(session, arguments, *, operation, guard):
    if not _provider_session_available(session):
        return {}
    case = _provider_case(session, arguments)
    try:
        guard(case)
    except cases.CaseValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    return {
        "preconditions": {"case": _case_snapshot(case)},
        "effects": {"entity": "case", "operation": operation},
        "recipient": None,
    }


def _cases_archive_context(session, arguments, *, actor=None, scope=None):
    return _guarded_case_context(
        session, arguments, operation="archive", guard=cases.assert_case_archivable
    )


def _cases_unarchive_context(session, arguments, *, actor=None, scope=None):
    return _guarded_case_context(
        session, arguments, operation="unarchive", guard=cases.assert_case_unarchivable
    )


def _cases_ack_context(session, arguments, *, actor=None, scope=None):
    return _guarded_case_context(
        session, arguments, operation="ack", guard=cases.assert_case_acknowledgeable
    )


def _cases_start_evaluation_context(session, arguments, *, actor=None, scope=None):
    return _guarded_case_context(
        session,
        arguments,
        operation="start_evaluation",
        guard=cases.assert_case_evaluation_startable,
    )


def _conversation_write_actor(session, actor) -> User:
    user = actor if isinstance(actor, User) else _provider_actor_user(session, actor)
    if not isinstance(user, User):
        raise ToolValidationError("authenticated actor required")
    return user


def _conversation_approved_snapshot(execution_context) -> dict:
    preconditions = execution_context.get("preconditions") if isinstance(execution_context, dict) else None
    snapshot = preconditions.get("conversation") if isinstance(preconditions, dict) else None
    if not isinstance(snapshot, dict) or type(snapshot.get("version")) is not int:
        raise ToolValidationError("approval preconditions are required")
    return snapshot


def _conversation_precondition_check(approved_snapshot: dict):
    """Revalidate the approved snapshot under the row lock, right before the write."""

    def check(session, conversation):
        from app.services import conversations

        if _conversation_snapshot(session, conversation) != approved_snapshot:
            raise conversations.ConversationValidationError(
                "preconditions are no longer satisfied", status=409
            )

    return check


def _conversation_command_id(request_id, operation_id) -> str:
    command_id = request_id if isinstance(request_id, str) and request_id else operation_id
    if not isinstance(command_id, str) or not command_id:
        raise ToolValidationError("approval operation id required")
    return command_id


def _set_conversation_state_tool(
    session, args, *, actor=None, operation_id=None, request_id=None, execution_context=None
):
    from app.services import conversations

    actor_user = _conversation_write_actor(session, actor)
    command_id = _conversation_command_id(request_id, operation_id)
    approved_snapshot = _conversation_approved_snapshot(execution_context)
    conversation = conversations.get_conversation(session, args.conversation_id)
    if conversation is None:
        raise ToolValidationError("conversation not found")
    try:
        state = conversations.validate_conversation_state(args.state)
        updated = conversations.change_state(
            session,
            conversation.id,
            actor_user,
            state,
            approved_snapshot["version"],
            command_id,
            commit=False,
            precondition_check=_conversation_precondition_check(approved_snapshot),
        )
    except conversations.ConversationValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    except HTTPException as exc:
        raise ToolValidationError(str(exc.detail)) from exc
    session.flush()
    return _conversation_detail_projection(session, updated)


def _assign_conversation_tool(
    session, args, *, actor=None, operation_id=None, request_id=None, execution_context=None
):
    from app.services import conversations

    actor_user = _conversation_write_actor(session, actor)
    command_id = _conversation_command_id(request_id, operation_id)
    approved_snapshot = _conversation_approved_snapshot(execution_context)
    conversation = conversations.get_conversation(session, args.conversation_id)
    if conversation is None:
        raise ToolValidationError("conversation not found")
    try:
        updated = conversations.assign(
            session,
            conversation.id,
            actor_user,
            args.responsible_id,
            approved_snapshot["version"],
            command_id,
            commit=False,
            precondition_check=_conversation_precondition_check(approved_snapshot),
        )
    except conversations.ConversationValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    except HTTPException as exc:
        raise ToolValidationError(str(exc.detail)) from exc
    session.flush()
    return _conversation_detail_projection(session, updated)


def _conversation_snapshot(session, conversation) -> dict:
    from app.services import conversations

    window = conversations.reply_window(session, conversation)
    return {
        "id": conversation.id,
        "state": conversation.state.value,
        "version": conversation.version,
        "responsible_id": conversation.responsible_id,
        "reply_window": {
            "open": window["open"],
            "latest_inbound_id": window["latest_inbound_id"],
            "latest_inbound_at": _iso(window["latest_inbound_at"]),
            "expires_at": _iso(window["expires_at"]),
        },
    }


def _provider_conversation(session, arguments):
    from app.services import conversations

    conversation_id = arguments.get("conversation_id")
    if (
        isinstance(conversation_id, int)
        and not isinstance(conversation_id, bool)
        and conversation_id > 0
    ):
        conversation = conversations.get_conversation(session, conversation_id)
    else:
        conversation = None
    if conversation is None:
        raise ToolValidationError("conversation not found")
    return conversation


def _conversations_set_state_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from app.services import conversations

    conversation = _provider_conversation(session, arguments)
    try:
        state = conversations.validate_conversation_state(arguments.get("state"))
        conversations.assert_legal_transition(conversation, state)
    except conversations.ConversationValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    return {
        "preconditions": {"conversation": _conversation_snapshot(session, conversation)},
        "effects": {
            "entity": "conversation",
            "operation": "set_state",
            "from_state": conversation.state.value,
            "to_state": state.value,
        },
        "recipient": None,
    }


def _conversations_assign_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from app.services import conversations

    conversation = _provider_conversation(session, arguments)
    actor_user = _provider_actor_user(session, actor)
    if not isinstance(actor_user, User):
        raise ToolValidationError("authenticated actor required")
    preconditions = {"conversation": _conversation_snapshot(session, conversation)}
    try:
        target = conversations.validate_assignment(
            session,
            actor=actor_user,
            responsible_id=arguments.get("responsible_id"),
            current_responsible_id=conversation.responsible_id,
        )
    except conversations.ConversationValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    if target is not None:
        preconditions["responsible_target"] = {
            "id": target.id,
            "username": target.username,
            "role": target.role.value if isinstance(target.role, Enum) else target.role,
            "active": True,
        }
    return {
        "preconditions": preconditions,
        "effects": {
            "entity": "conversation",
            "operation": "assign",
            "from_responsible_id": conversation.responsible_id,
            "to_responsible_id": arguments.get("responsible_id"),
        },
        "recipient": None,
    }


RETRY_OUTCOME_MISSING_ERROR = "recorded retry outcome is missing; manual reconciliation required"


def _enum_value(value):
    return value.value if isinstance(value, Enum) else value


def _message_write_projection(message) -> dict:
    from app.services.conversations import message_write_projection

    return message_write_projection(message)


def _http_error_detail(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("code") or detail)
    return str(detail)


def _messaging_conversation_preconditions(session, conversation) -> dict:
    """Frozen conversation snapshot of an assistant message write.

    The approved recipient phone lives only in the execution context `recipient` so a
    phone change classifies as `recipient differs from approved context`; the handler still
    revalidates it under the row lock (see the precondition check closures).
    """
    return {"conversation": _conversation_snapshot(session, conversation)}


def _recipient_phone_digest(phone: str | None) -> str:
    """Bind the approved recipient without exposing the raw phone in preconditions."""
    return hashlib.sha256((phone or "").encode("utf-8")).hexdigest()


def _retry_message_preconditions(session, conversation, message) -> dict:
    preconditions = _messaging_conversation_preconditions(session, conversation)
    preconditions["message"] = {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "delivery_status": _enum_value(message.delivery_status),
        "msg_type": _enum_value(message.msg_type),
        "text_sha256": hashlib.sha256((message.text or "").encode("utf-8")).hexdigest(),
        "delivery_attempts": message.delivery_attempts,
        "recipient_phone_sha256": _recipient_phone_digest(message.recipient_phone),
    }
    return preconditions


def _approved_messaging_preconditions(execution_context) -> dict:
    preconditions = execution_context.get("preconditions") if isinstance(execution_context, dict) else None
    conversation = preconditions.get("conversation") if isinstance(preconditions, dict) else None
    if not isinstance(conversation, dict) or type(conversation.get("version")) is not int:
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_recipient_phone(execution_context) -> str:
    recipient = execution_context.get("recipient") if isinstance(execution_context, dict) else None
    phone = recipient.get("phone") if isinstance(recipient, dict) else None
    if not isinstance(phone, str) or not phone:
        raise ToolValidationError("approval recipient is required")
    return phone


def _reply_precondition_check(approved_preconditions: dict, approved_phone: str):
    def check(session, conversation):
        from app.services import conversations

        if (
            _messaging_conversation_preconditions(session, conversation) != approved_preconditions
            or conversation.wa_phone != approved_phone
        ):
            raise conversations.ConversationValidationError(
                "preconditions are no longer satisfied", status=409
            )

    return check


def _retry_message_precondition_check(approved_preconditions: dict, approved_phone: str):
    def check(session, conversation, message):
        from app.services import conversations

        if (
            _retry_message_preconditions(session, conversation, message) != approved_preconditions
            or conversation.wa_phone != approved_phone
        ):
            raise conversations.ConversationValidationError(
                "preconditions are no longer satisfied", status=409
            )

    return check


def _provider_retry_message(session, arguments, conversation):
    from app.models import Message, MessageDirection

    message_id = arguments.get("message_id")
    if isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0:
        message = session.get(Message, message_id)
    else:
        message = None
    if (
        message is None
        or message.conversation_id != conversation.id
        or message.direction != MessageDirection.OUTBOUND
    ):
        raise ToolValidationError("outbound message not found in conversation")
    return message


def _conversations_reply_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from app.services import conversations

    conversation = _provider_conversation(session, arguments)
    detail = conversations.reply_eligibility_detail(session, conversation)
    if detail is not None:
        raise ToolValidationError(detail)
    return {
        "preconditions": _messaging_conversation_preconditions(session, conversation),
        "effects": {
            "entity": "message",
            "operation": "reply",
            "conversation_id": conversation.id,
            "msg_type": "text",
        },
        "recipient": {"phone": conversation.wa_phone},
    }


def _conversations_retry_message_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from app.services import conversations

    conversation = _provider_conversation(session, arguments)
    message = _provider_retry_message(session, arguments, conversation)
    verdict = conversations.retry_eligibility_for_message(
        session, message, conversation, consumer="assistant"
    )
    if not verdict.eligible:
        raise ToolValidationError(verdict.detail, code=verdict.code)
    return {
        "preconditions": _retry_message_preconditions(session, conversation, message),
        "effects": {
            "entity": "message",
            "operation": "retry_message",
            "conversation_id": conversation.id,
            "message_id": message.id,
        },
        "recipient": {"phone": conversation.wa_phone},
    }


def _provider_customer(session, customer_id):
    if type(customer_id) is not int or customer_id <= 0:
        raise ToolValidationError("customer not found")
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise ToolValidationError("customer not found")
    return customer


def _customers_create_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from sqlalchemy import select

    phone_e164 = customers.normalize_phone_e164(arguments.get("phone") or "")
    if not phone_e164:
        raise ToolValidationError("phone cannot be normalized to E.164")
    existing_id = session.scalar(
        select(Customer.id).where(Customer.phone_e164 == phone_e164)
    )
    if existing_id is not None:
        raise ToolValidationError(f"phone already belongs to customer {existing_id}")
    return {
        "preconditions": {"phone_e164": phone_e164, "existing_customer_id": None},
        "effects": {"entity": "customer", "operation": "create"},
        "recipient": None,
    }


def _customers_update_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    customer = _provider_customer(session, arguments.get("customer_id"))
    fields = []
    for field in _CUSTOMER_PROFILE_FIELDS:
        value = arguments.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ToolValidationError("profile fields cannot be empty")
        fields.append(field)
    return {
        "preconditions": {"customer": _customer_write_snapshot(customer)},
        "effects": {
            "entity": "customer",
            "operation": "update",
            "fields": sorted(fields),
        },
        "recipient": None,
    }


def _customers_set_state_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    customer = _provider_customer(session, arguments.get("customer_id"))
    try:
        target = CustomerState(arguments.get("state"))
        customers.validate_customer_transition(
            session, customer, target, reason=arguments.get("reason")
        )
    except (customers.InvalidStateTransition, ValueError) as exc:
        raise ToolValidationError(str(exc)) from exc
    work = customers.customer_unresolved_work(session, customer.id)
    return {
        "preconditions": {
            "customer": _customer_state_snapshot(customer),
            "unresolved_work": work,
        },
        "effects": {
            "entity": "customer",
            "operation": "set_state",
            "from_state": _customer_state_value(customer),
            "to_state": target.value,
        },
        "recipient": None,
    }


def _customers_archive_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    customer = _provider_customer(session, arguments.get("customer_id"))
    return {
        "preconditions": {"customer": _customer_archive_snapshot(customer)},
        "effects": {"entity": "customer", "operation": "archive"},
        "recipient": None,
    }


def _customers_unarchive_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    customer = _provider_customer(session, arguments.get("customer_id"))
    return {
        "preconditions": {"customer": _customer_archive_snapshot(customer)},
        "effects": {"entity": "customer", "operation": "unarchive"},
        "recipient": None,
    }


def _customers_merge_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    first = _provider_customer(session, arguments.get("customer_id"))
    second = _provider_customer(session, arguments.get("other_customer_id"))
    try:
        preview = customers.preview_customer_merge(session, first, second)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    resolution = {
        "survivor_id": preview["survivor_id"],
        "loser_id": preview["loser_id"],
    }
    survivor = first if resolution["survivor_id"] == first.id else second
    loser = second if survivor.id == first.id else first
    if survivor.archived_at is not None:
        raise _archived_proposal_error(survivor, "customers.merge")
    if callable(getattr(session, "execute", None)):
        incoming_open_work = customers._open_work_fingerprint(session, loser.id)
    else:
        incoming_open_work = {
            "open_cases": [], "booked_visits": [], "has_open_work": False,
        }
    state = _customer_state_value(survivor)
    new_cycle = state in _CLOSED_CUSTOMER_STATE_VALUES and incoming_open_work["has_open_work"]
    return {
        "preconditions": {
            "first": _customer_write_snapshot(first),
            "second": _customer_write_snapshot(second),
            "resolution": resolution,
            "survivor": _customer_write_state_snapshot(survivor),
            "incoming_open_work": incoming_open_work,
        },
        "effects": {
            "entity": "customer",
            "operation": "merge",
            **resolution,
            "new_cycle": new_cycle,
            "new_cycle_message": (
                _new_cycle_message(state, "realizar esta fusión") if new_cycle else None
            ),
        },
        "recipient": None,
    }


def _kb_propose_document_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    title = arguments.get("title")
    if not isinstance(title, str):
        raise ToolValidationError("invalid arguments for kb.propose_document")
    key = _kb_title_key(title)
    existing_id = kb.active_document_id_by_title_key(session, key)
    if existing_id is not None:
        raise ToolValidationError(
            f"a knowledge document with this title already exists: id {existing_id}"
        )
    return {
        "preconditions": {"title_key": key, "existing_document_id": None},
        "effects": {
            "entity": "kb_document",
            "operation": "propose_document",
            "visibility": arguments.get("visibility"),
        },
        "recipient": None,
    }


def _settings_update_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from app.services import settings as settings_service

    key = arguments.get("key")
    if not isinstance(key, str) or key not in ASSISTANT_WRITABLE_SETTINGS:
        raise ToolValidationError(f"setting key is not assistant-writable: {key!r}")
    try:
        settings_service.validate_assistant_setting(key, arguments.get("value"), session=session)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    return {
        "preconditions": {
            "key": key,
            "before": settings_service.setting_before_snapshot(session, key),
        },
        "effects": {"entity": "settings", "operation": "update", "key": key},
        "recipient": None,
    }


def _settings_revert_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    from app.services import settings as settings_service

    key = arguments.get("key")
    version = arguments.get("version")
    if not isinstance(key, str) or key not in ASSISTANT_WRITABLE_SETTINGS:
        raise ToolValidationError(f"setting key is not assistant-writable: {key!r}")
    try:
        target = settings_service.setting_version_content(session, key, version)
    except KeyError as exc:
        raise ToolValidationError(
            f"setting version {version} was not recorded for key {key!r}"
        ) from exc
    if target is not None:
        try:
            settings_service.validate_assistant_setting(key, target, session=session)
        except ValueError as exc:
            raise ToolValidationError(str(exc)) from exc
    return {
        "preconditions": {
            "key": key,
            "version": version,
            "target": target,
            "before": settings_service.setting_before_snapshot(session, key),
        },
        "effects": {
            "entity": "settings",
            "operation": "revert",
            "key": key,
            "version": version,
        },
        "recipient": None,
    }


def _project_create_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    slug = arguments.get("slug")
    name = arguments.get("name")
    purpose = arguments.get("purpose")
    if not all(isinstance(value, str) for value in (slug, name, purpose)):
        raise ToolValidationError("invalid arguments for project.create")
    owner_id = _provider_actor_id(actor)
    snapshot = projects.create_conflict_snapshot(
        session, slug, name, purpose, owner_id=owner_id
    )
    if snapshot["slug_conflict"] is not None:
        raise ToolValidationError(f"project slug {snapshot['slug']!r} already exists")
    return {
        "preconditions": snapshot,
        "effects": {
            "entity": "project",
            "operation": "create",
            "slug": snapshot["slug"],
        },
        "recipient": None,
    }


def _project_rename_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    slug = arguments.get("project")
    name = arguments.get("name")
    if not isinstance(slug, str) or not isinstance(name, str):
        raise ToolValidationError("invalid arguments for project.rename")
    if not name.strip():
        raise ToolValidationError("project name cannot be empty")
    owner_id = _provider_actor_id(actor)
    project = _provider_project_by_slug(session, slug, owner_id)
    if project is None:
        raise ToolValidationError(
            f"project {projects.normalize_slug(slug)!r} not found"
        )
    snapshot = projects.rename_preconditions_snapshot(session, project, name)
    if (
        snapshot["project_conflict"] is not None
        or snapshot["alias_conflict"] is not None
    ):
        raise ToolValidationError(
            f"project alias {snapshot['target_alias']!r} already exists"
        )
    return {
        "preconditions": snapshot,
        "effects": {
            "entity": "project",
            "operation": "rename",
            "slug": snapshot["project"]["slug"],
            "target_alias": snapshot["target_alias"],
        },
        "recipient": None,
    }


def _project_archive_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    slug = arguments.get("project")
    if not isinstance(slug, str):
        raise ToolValidationError("invalid arguments for project.archive")
    owner_id = _provider_actor_id(actor)
    project = _provider_project_by_slug(session, slug, owner_id)
    if project is None:
        raise ToolValidationError(
            f"project {projects.normalize_slug(slug)!r} not found"
        )
    if project.slug == "default":
        raise ToolValidationError("default project cannot be archived")
    return {
        "preconditions": projects.archive_preconditions_snapshot(project),
        "effects": {
            "entity": "project",
            "operation": "archive",
            "slug": project.slug,
        },
        "recipient": None,
    }


def _project_merge_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    source_arg = arguments.get("source")
    target_arg = arguments.get("target")
    if not isinstance(source_arg, str) or not isinstance(target_arg, str):
        raise ToolValidationError("invalid arguments for project.merge")
    source_slug = projects.normalize_slug(source_arg)
    target_slug = projects.normalize_slug(target_arg)
    if source_slug == target_slug:
        raise ToolValidationError("cannot merge a project into itself")
    owner_id = _provider_actor_id(actor)
    source = _provider_project_by_slug(session, source_arg, owner_id)
    if source is None:
        raise ToolValidationError(f"project {source_slug!r} not found")
    target = _provider_project_by_slug(session, target_arg, owner_id)
    if target is None:
        raise ToolValidationError(f"project {target_slug!r} not found")
    if source.slug == "default":
        raise ToolValidationError("default project cannot be merged away")
    snapshot = projects.merge_preconditions_snapshot(session, source, target)
    if snapshot["alias_conflict"] is not None:
        raise ToolValidationError(f"project alias {source.slug!r} already exists")
    if snapshot["memory_conflicts"]:
        raise ToolValidationError("merge conflict: byte-different memory composite key")
    return {
        "preconditions": snapshot,
        "effects": {
            "entity": "project",
            "operation": "merge",
            "source": source.slug,
            "target": target.slug,
        },
        "recipient": None,
    }


def _automation_create_rule_context(session, arguments, *, actor=None, scope=None):
    if not _provider_session_available(session):
        return {}
    recipe_id = arguments.get("recipe_id")
    parameters = arguments.get("parameters") or {}
    if not isinstance(recipe_id, str):
        raise ToolValidationError("invalid arguments for automation.create_rule")
    recipe = recipes.get_recipe(recipe_id)
    if recipe is None:
        raise ToolValidationError("unknown recipe")
    if not isinstance(parameters, dict):
        raise ToolValidationError("parameters must be an object")
    try:
        validated = recipe.validate_parameters(parameters)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    snapshot = automation_installations.install_preconditions_snapshot(
        session, recipe_id, validated
    )
    if snapshot["active_installation_id"] is not None:
        raise ToolValidationError("recipe already installed")
    return {
        "preconditions": snapshot,
        "effects": {
            "entity": "automation_installation",
            "operation": "create_rule",
            "recipe_id": recipe_id,
        },
        "recipient": None,
    }


def _reply_conversation_tool(
    session, args, *, actor=None, operation_id=None, request_id=None, execution_context=None
):
    from app.services import conversations
    from app.services.send import deliver_message

    actor_user = _conversation_write_actor(session, actor)
    command_id = _conversation_command_id(request_id, operation_id)
    approved_preconditions = _approved_messaging_preconditions(execution_context)
    approved_phone = _approved_recipient_phone(execution_context)
    conversation = conversations.get_conversation(session, args.conversation_id)
    if conversation is None:
        raise ToolValidationError("conversation not found")
    try:
        message = conversations.send_operator_message(
            session,
            conversation.id,
            actor_user,
            args.text,
            command_id,
            commit=False,
            precondition_check=_reply_precondition_check(approved_preconditions, approved_phone),
        )
    except conversations.ConversationValidationError as exc:
        raise ToolValidationError(str(exc)) from exc
    except HTTPException as exc:
        raise ToolValidationError(_http_error_detail(exc)) from exc
    # Persist the pending message before the Meta wait so no transaction or row lock is
    # held across the network call; the provider receives the approved recipient only.
    session.commit()
    delivered = deliver_message(message.id, recipient=approved_phone)
    return _message_write_projection(delivered)


def _retry_conversation_message_tool(
    session, args, *, actor=None, operation_id=None, request_id=None, execution_context=None
):
    from app.services import conversations
    from app.services.send import deliver_retry_message

    actor_user = _conversation_write_actor(session, actor)
    command_id = _conversation_command_id(request_id, operation_id)
    approved_preconditions = _approved_messaging_preconditions(execution_context)
    approved_phone = _approved_recipient_phone(execution_context)
    try:
        result = deliver_retry_message(
            args.message_id,
            conversation_id=args.conversation_id,
            request_id=command_id,
            actor_id=actor_user.id,
            expected_status="failed",
            consumer="assistant",
            recipient=approved_phone,
            precondition_check=_retry_message_precondition_check(
                approved_preconditions, approved_phone
            ),
            session=session,
        )
    except conversations.RetryRejectedError as exc:
        if exc.code == "retry_outcome_unavailable":
            raise ToolValidationError(RETRY_OUTCOME_MISSING_ERROR, code=exc.code) from exc
        raise ToolValidationError(exc.detail, code=exc.code) from exc
    except conversations.ConversationValidationError as exc:
        raise ToolValidationError(str(exc), code=getattr(exc, "code", None)) from exc
    except HTTPException as exc:
        raise ToolValidationError(_http_error_detail(exc)) from exc
    if not result.created:
        # A replay returns only the outcome recorded by the original operation; the live
        # row is never reconstructed into an outcome.
        if result.outcome is not None:
            return _plain({
                field: result.outcome[field] for field in conversations.MESSAGE_WRITE_FIELDS
            })
        raise ToolValidationError(RETRY_OUTCOME_MISSING_ERROR)
    return _plain(conversations.message_write_projection(result.message))


def _assignable_users(session, args: AssignableUsersArgs, *, role=None, actor=None):
    if args.domain == "conversations" and role == UserRole.OPERADOR.value and actor is None:
        raise ToolValidationError("assignable users require the authenticated actor")
    rows = users.list_assignable_users(
        session,
        domain=args.domain,
        actor=actor,
        query=args.query,
        limit=args.limit,
    )
    return {
        "users": [
            {
                "id": user.id,
                "username": _preview_text(user.username, ASSIGNABLE_USERNAME_PREVIEW_CHARS),
                **({"name": _preview_text(user.name, ASSIGNABLE_NAME_PREVIEW_CHARS)} if user.name is not None else {}),
                "role": user.role.value,
            }
            for user in rows
        ]
    }


def _retrieve_kb(session, args: KbArgs, *, project_id: int | None = None, role: str | None = None):
    # The Lumat assistant is internal and reads the whole corpus, including internal
    # documents. The technician-facing agent is scoped to the customer audience so
    # internal documents never reach the tecnico role (S9).
    audience = KbVisibility.CUSTOMER if role == UserRole.TECNICO.value else None
    return kb.retrieve(
        session, args.query, top_k=args.top_k, audience=audience,
        project_id=project_id, global_only=project_id is None,
    )


def _kb_title_key(title: str) -> str:
    """Collapse a title to the key that decides whether it already exists."""
    return " ".join(title.split()).casefold()


_SETTING_BEFORE_FIELDS = ("present", "value", "stored")


def _is_json_value(value) -> bool:
    if value is None or isinstance(value, (str, bool, int, float)):
        return True
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_value(item) for key, item in value.items())
    return False


def _valid_setting_before_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_SETTING_BEFORE_FIELDS):
        return False
    if type(snapshot.get("present")) is not bool:
        return False
    if not _is_json_value(snapshot.get("value")) or not _is_json_value(snapshot.get("stored")):
        return False
    return snapshot["present"] or snapshot["stored"] is None


def _approved_kb_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not isinstance(preconditions, dict) or set(preconditions) != {
        "title_key", "existing_document_id"
    }:
        raise ToolValidationError("approval preconditions are required")
    key = preconditions.get("title_key")
    if (
        not isinstance(key, str)
        or not key.strip()
        or preconditions.get("existing_document_id") is not None
    ):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_settings_update_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not isinstance(preconditions, dict) or set(preconditions) != {"key", "before"}:
        raise ToolValidationError("approval preconditions are required")
    key = preconditions.get("key")
    if (
        not isinstance(key, str)
        or not key.strip()
        or not _valid_setting_before_snapshot(preconditions.get("before"))
    ):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_settings_revert_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not isinstance(preconditions, dict) or set(preconditions) != {
        "key", "version", "target", "before"
    }:
        raise ToolValidationError("approval preconditions are required")
    key = preconditions.get("key")
    version = preconditions.get("version")
    if (
        not isinstance(key, str)
        or not key.strip()
        or type(version) is not int
        or version < 0
        or not _is_json_value(preconditions.get("target"))
        or not _valid_setting_before_snapshot(preconditions.get("before"))
    ):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _lock_setting_before_for_write(session, key: str) -> dict:
    from app.services import settings as settings_service

    if callable(getattr(session, "scalar", None)):
        return settings_service.lock_setting_snapshot(session, key)
    return settings_service.setting_before_snapshot(session, key)


_PROJECT_SNAPSHOT_FIELDS = ("id", "slug", "name", "status")
_PROJECT_CANDIDATE_FIELDS = ("slug", "name", "similarity")
_PROJECT_CREATE_PRECONDITION_FIELDS = (
    "slug", "name", "purpose", "slug_conflict", "purpose_conflict", "semantic_candidates"
)
_PROJECT_RENAME_PRECONDITION_FIELDS = (
    "project", "target_alias", "project_conflict", "alias_conflict"
)
_PROJECT_MERGE_PRECONDITION_FIELDS = (
    "source", "target", "aliases", "alias_conflict",
    "memory_conflicts", "memory_collisions", "resolution",
)
_AUTOMATION_PRECONDITION_FIELDS = (
    "recipe_id", "parameters", "active_installation_id", "latest_installation_id"
)


def _valid_project_snapshot(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_PROJECT_SNAPSHOT_FIELDS):
        return False
    return (
        type(snapshot["id"]) is int
        and snapshot["id"] > 0
        and all(isinstance(snapshot[field], str) and snapshot[field] for field in ("slug", "name", "status"))
    )


def _valid_project_candidate(candidate) -> bool:
    if not isinstance(candidate, dict) or set(candidate) != set(_PROJECT_CANDIDATE_FIELDS):
        return False
    similarity = candidate["similarity"]
    return (
        isinstance(candidate["slug"], str)
        and bool(candidate["slug"])
        and isinstance(candidate["name"], str)
        and type(similarity) in {int, float}
    )


def _valid_project_create_preconditions(preconditions) -> bool:
    if (
        not isinstance(preconditions, dict)
        or set(preconditions) != set(_PROJECT_CREATE_PRECONDITION_FIELDS)
    ):
        return False
    if not all(
        isinstance(preconditions[field], str) and preconditions[field].strip()
        for field in ("slug", "name", "purpose")
    ):
        return False
    if preconditions["slug_conflict"] is not None:
        return False
    purpose_conflict = preconditions["purpose_conflict"]
    if purpose_conflict is not None and not _valid_project_candidate(purpose_conflict):
        return False
    candidates = preconditions["semantic_candidates"]
    return isinstance(candidates, list) and all(
        _valid_project_candidate(candidate) for candidate in candidates
    )


def _valid_project_rename_preconditions(preconditions) -> bool:
    if (
        not isinstance(preconditions, dict)
        or set(preconditions) != set(_PROJECT_RENAME_PRECONDITION_FIELDS)
    ):
        return False
    return (
        _valid_project_snapshot(preconditions["project"])
        and isinstance(preconditions["target_alias"], str)
        and bool(preconditions["target_alias"].strip())
        and preconditions["project_conflict"] is None
        and preconditions["alias_conflict"] is None
    )


def _valid_project_archive_preconditions(preconditions) -> bool:
    return (
        isinstance(preconditions, dict)
        and set(preconditions) == {"project"}
        and _valid_project_snapshot(preconditions["project"])
    )


def _valid_memory_conflict(entry) -> bool:
    return (
        isinstance(entry, dict)
        and set(entry) == {"scope", "entity_id", "topic_key"}
        and all(isinstance(value, str) for value in entry.values())
    )


def _valid_memory_collision(entry) -> bool:
    if not isinstance(entry, dict) or entry.get("kind") not in {"composite", "hash"}:
        return False
    if not all(
        isinstance(entry.get(field), str)
        for field in ("scope", "entity_id", "topic_key")
    ):
        return False
    if type(entry.get("source_id")) is not int or type(entry.get("target_id")) is not int:
        return False
    if "normalized_hash" in entry and not isinstance(entry["normalized_hash"], str):
        return False
    return True


def _valid_project_merge_preconditions(preconditions) -> bool:
    if (
        not isinstance(preconditions, dict)
        or set(preconditions) != set(_PROJECT_MERGE_PRECONDITION_FIELDS)
    ):
        return False
    source = preconditions["source"]
    target = preconditions["target"]
    if not _valid_project_snapshot(source) or not _valid_project_snapshot(target):
        return False
    aliases = preconditions["aliases"]
    if (
        not isinstance(aliases, dict)
        or set(aliases) != {"source", "target"}
        or not all(
            isinstance(values, list) and all(isinstance(value, str) for value in values)
            for values in aliases.values()
        )
    ):
        return False
    if preconditions["alias_conflict"] is not None:
        return False
    conflicts = preconditions["memory_conflicts"]
    if conflicts != [] or not isinstance(conflicts, list):
        return False
    collisions = preconditions["memory_collisions"]
    if not isinstance(collisions, list) or not all(
        _valid_memory_collision(entry) for entry in collisions
    ):
        return False
    resolution = preconditions["resolution"]
    if (
        not isinstance(resolution, dict)
        or set(resolution) != {"source_slug", "target_slug", "source_status", "target_alias"}
        or not all(isinstance(value, str) and value for value in resolution.values())
        or resolution["source_slug"] != source["slug"]
        or resolution["target_slug"] != target["slug"]
        or resolution["source_status"] != "archived"
        or resolution["target_alias"] != source["slug"]
    ):
        return False
    return True


def _valid_automation_preconditions(preconditions) -> bool:
    if (
        not isinstance(preconditions, dict)
        or set(preconditions) != set(_AUTOMATION_PRECONDITION_FIELDS)
    ):
        return False
    recipe_id = preconditions["recipe_id"]
    parameters = preconditions["parameters"]
    if not isinstance(recipe_id, str) or not recipe_id.strip():
        return False
    if not isinstance(parameters, dict) or not _is_json_value(parameters):
        return False
    if preconditions["active_installation_id"] is not None:
        return False
    latest = preconditions["latest_installation_id"]
    return latest is None or (type(latest) is int and latest > 0)


def _approved_project_create_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not _valid_project_create_preconditions(preconditions):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_project_rename_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not _valid_project_rename_preconditions(preconditions):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_project_archive_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not _valid_project_archive_preconditions(preconditions):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_project_merge_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not _valid_project_merge_preconditions(preconditions):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _approved_automation_preconditions(execution_context) -> dict:
    preconditions = _execution_preconditions(execution_context)
    if not _valid_automation_preconditions(preconditions):
        raise ToolValidationError("approval preconditions are required")
    return preconditions


def _provider_actor_id(actor) -> int | None:
    value = actor.get("id") if isinstance(actor, dict) else getattr(actor, "id", None)
    return value if type(value) is int and value > 0 else None


def _provider_project_by_slug(session, slug, owner_id):
    from sqlalchemy import select
    from app.models import Project

    if not isinstance(slug, str) or not slug.strip():
        return None
    normalized = projects.normalize_slug(slug)
    owner_filter = (
        Project.owner_id.is_(None) if owner_id is None else Project.owner_id == owner_id
    )
    return session.scalar(
        select(Project).where(Project.slug == normalized, owner_filter)
    )


def _handler_owner_id(owner_id, actor) -> int | None:
    return owner_id if owner_id is not None else _provider_actor_id(actor)


def _propose_kb_document(session, args: KbProposeDocumentArgs, *, actor=None, execution_context=None):
    """Ingest one approved knowledge document into the customer corpus (S1).

    A duplicate title is refused instead of created: two documents answering the
    same question compete for the same retrieval slot, and the assistant would
    have no way to know which one the bot cited. The check is Python-side because
    the key folds case and runs of whitespace, which SQL does not, so the write
    table-locks the document table and revalidates absence under that lock.
    """
    from sqlalchemy import func, select
    from app.models import DocumentFormat, KbChunk

    approved = _approved_kb_preconditions(execution_context)
    key = _kb_title_key(args.title)
    if key != approved["title_key"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    kb.lock_document_titles_for_write(session)
    if kb.active_document_id_by_title_key(session, key) is not None:
        raise ToolValidationError("preconditions are no longer satisfied")
    with _handler_savepoint(session):
        doc = kb.ingest_document(
            session,
            title=" ".join(args.title.split()),
            fmt=DocumentFormat.MD,
            content=b"",
            content_text=args.content,
            actor="assistant",
            visibility=KbVisibility(args.visibility),
            project_id=None,
        )
        session.flush()
    chunks = session.scalar(
        select(func.count())
        .select_from(KbChunk)
        .where(KbChunk.document_id == doc.id, KbChunk.version == doc.version)
    )
    return {
        "document_id": doc.id,
        "title": doc.title,
        "version": doc.version,
        "visibility": doc.visibility.value,
        # Only a customer-visible global document reaches the WhatsApp bot.
        "visible_to_whatsapp": doc.visibility is KbVisibility.CUSTOMER and doc.project_id is None,
        "chunks": int(chunks or 0),
    }


def _kpis(session, args: KpiArgs):
    # dashboard imports panel serializers; defer it to avoid loading the panel
    # router while the assistant registry is being imported.
    from app.services import dashboard

    return dashboard.compute_kpis(session, args.window_days)


def _chatbot_metrics(session, args: ChatbotMetricsArgs):
    from app.services import analytics

    return analytics.chatbot_metrics(session, args.window_days)


def _chatbot_simulate(session, args: ChatbotSimulateArgs):
    from app.services.settings import get_simulation_enabled

    if not get_simulation_enabled(session):
        # S3: refused by default, as a typed tool error the runtime already turns
        # into a readable tool result (`app/chat/assistant/nodes.py:1199`). A bare
        # RuntimeError would be caught as a crash instead of a refusal.
        raise ToolExecutionError(
            "chatbot.simulate is disabled; enable setting 'chatbot.simulation_enabled' to run simulations"
        )
    return chat_simulation.simulate(session, args.messages)


def _chatbot_eval_regression(_session, args: ChatbotEvalRegressionArgs):
    return chat_regression.run_regression(args.scenarios, args.baseline_run_tag)


def _chatbot_conversations(session, args: ChatbotConversationsArgs):
    from app.services import analytics

    return analytics.chatbot_conversations(session, args.window_days, args.signal, args.limit)


def _conversation_transcript(session, args: ConversationTranscriptArgs):
    from app.services import conversations

    return conversations.conversation_transcript(session, args.conversation_id, args.limit)


def _update_setting(session, args: SettingsUpdateArgs, *, actor=None, execution_context=None):
    from app.services import settings as settings_service

    approved = _approved_settings_update_preconditions(execution_context)
    if approved["key"] != args.key:
        raise ToolValidationError("preconditions are no longer satisfied")
    try:
        value = settings_service.validate_assistant_setting(
            args.key, args.value, session=session
        )
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    current = _lock_setting_before_for_write(session, args.key)
    if current != approved["before"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    try:
        with _handler_savepoint(session):
            settings_service.set_setting(
                session,
                args.key,
                value,
                actor="assistant",
                expected_before=approved["before"],
            )
    except settings_service.SettingPreconditionError as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    return {"key": args.key, "value": value, "updated": True}


def _read_setting(session, args: SettingsReadArgs):
    from app.services import settings as settings_service

    if args.key is not None:
        if args.key not in ASSISTANT_WRITABLE_SETTINGS:
            raise ToolValidationError(f"setting key is not assistant-readable: {args.key!r}")
        keys = [args.key]
    else:
        keys = sorted(ASSISTANT_WRITABLE_SETTINGS)
    # Four writable keys have no SETTINGS_DEFAULTS row; their effective value is what the
    # runtime getter resolves (the shipped conduct/texts or `{}`), never a bare null.
    effective_readers = {
        settings_service.CAPTURE_QUESTIONS_KEY: settings_service.get_capture_questions,
        settings_service.REPLY_TEXTS_KEY: settings_service.get_reply_texts,
        settings_service.CHAT_CONDUCT_KEY: settings_service.get_conduct,
        settings_service.PERSONA_TEXTS_KEY: settings_service.get_persona_texts,
    }

    def effective(key: str):
        reader = effective_readers.get(key)
        if reader is not None:
            return reader(session)
        return settings_service.get_setting(session, key)

    # `assistant.capabilities` answered this same question the same way: an inventory with more
    # entries than MAX_ITEMS cannot travel as a dict or list, because `_plain` cuts it at that
    # bound in silence and the 26 readable keys would lose the last six without a word. Each
    # line carries the exact key and its effective value, JSON-encoded so types survive intact.
    lines = [
        f"{key}: {json.dumps(effective(key), ensure_ascii=False, default=str)}"
        for key in keys
    ]
    return {"count": len(keys), "settings": "\n".join(lines)}


def _revert_setting(session, args: SettingsRevertArgs, *, actor=None, execution_context=None):
    from app.services import settings as settings_service

    approved = _approved_settings_revert_preconditions(execution_context)
    if approved["key"] != args.key or approved["version"] != args.version:
        raise ToolValidationError("preconditions are no longer satisfied")
    if args.key not in ASSISTANT_WRITABLE_SETTINGS:
        raise ToolValidationError(f"setting key is not assistant-writable: {args.key!r}")
    try:
        target = settings_service.setting_version_content(session, args.key, args.version)
    except KeyError as exc:
        raise ToolValidationError(
            f"setting version {args.version} was not recorded for key {args.key!r}"
        ) from exc
    if target != approved["target"]:
        raise ToolValidationError("preconditions are no longer satisfied")

    value = target
    if target is None:
        current = _lock_setting_before_for_write(session, args.key)
        if current != approved["before"]:
            raise ToolValidationError("preconditions are no longer satisfied")
        try:
            with _handler_savepoint(session):
                settings_service.delete_setting(
                    session,
                    args.key,
                    actor="assistant",
                    expected_before=approved["before"],
                )
        except settings_service.SettingPreconditionError as exc:
            raise ToolValidationError("preconditions are no longer satisfied") from exc
    else:
        try:
            value = settings_service.validate_assistant_setting(
                args.key, target, session=session
            )
        except ValueError as exc:
            raise ToolValidationError(str(exc)) from exc
        current = _lock_setting_before_for_write(session, args.key)
        if current != approved["before"]:
            raise ToolValidationError("preconditions are no longer satisfied")
        try:
            with _handler_savepoint(session):
                settings_service.set_setting(
                    session,
                    args.key,
                    value,
                    actor="assistant",
                    expected_before=approved["before"],
                )
        except settings_service.SettingPreconditionError as exc:
            raise ToolValidationError("preconditions are no longer satisfied") from exc
    return {"key": args.key, "version": args.version, "value": value, "reverted": True}


def _personal_memory_entity(parsed, *, owner_id: int | None, operation: str) -> str:
    """S16: the personal axis derives its identity server-side or fails closed.

    The caller chooses the axis, never the identity: an `entity_id` in this scope is
    refused (naming the argument, so the refusal is not mistaken for a schema typo), and
    the entity is the canonical user entity of the authenticated owner.
    """
    if parsed.entity_id is not None:
        raise ToolValidationError(
            f"personal memory {operation} does not accept entity_id: the identity comes from the authenticated owner"
        )
    if type(owner_id) is not int or owner_id <= 0:
        raise ToolValidationError(
            f"personal memory {operation} requires a positive authenticated owner_id"
        )
    return memory.user_memory_entity(owner_id)


CUSTOMER_MEMORY_READ_FIELDS = (
    "id",
    "scope",
    "entity_id",
    "topic_key",
    "titulo",
    "tipo",
    "contenido",
    "pin",
    "review_after",
    "created_at",
    "updated_at",
)


def _customer_memory_projection(row) -> dict:
    """Explicit digest: embedding and storage metadata never leave the tool."""
    values = {
        "id": row.id,
        "scope": row.scope,
        "entity_id": row.entity_id,
        "topic_key": row.topic_key,
        "titulo": row.titulo,
        "tipo": row.tipo,
        "contenido": (row.contenido or "")[:MEMORY_READ_DIGEST_CONTENT_LIMIT],
        "pin": bool(getattr(row, "pin", False)),
        "review_after": row.review_after,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    return {field: values[field] for field in CUSTOMER_MEMORY_READ_FIELDS}


def _read_memory(session, args: MemoryArgs, *, trusted_thread_id: int | None, proyecto: str = "default", owner_id: int | None = None):
    parsed = args.root
    if parsed.scope == "own":
        if type(trusted_thread_id) is not int or trusted_thread_id <= 0:
            raise ToolValidationError("own memory read requires a positive trusted thread id")
        authorization = None if proyecto == memory.WRITABLE_PROYECTO else projects.agent_context(session, proyecto, owner_id=owner_id)
        memory_owner = authorization.owner_id if authorization is not None else None
        thread_rows = memory.list_for_entity(
            session, scope="panel", entity_id=memory.thread_memory_entity(trusted_thread_id), proyecto=proyecto, owner_id=memory_owner
        )
        agent_rows = memory.list_for_entity(
            session, scope="agent", entity_id=memory.agent_memory_entity(proyecto), proyecto=proyecto, owner_id=memory_owner
        )
        user_rows = []
        if type(owner_id) is int and owner_id > 0:
            user_rows = memory.list_for_entity(
                session, scope="user", entity_id=memory.user_memory_entity(owner_id), proyecto="default", owner_id=owner_id
            )
        if parsed.topic:
            thread_rows = [row for row in thread_rows if row.topic_key == parsed.topic]
            agent_rows = [row for row in agent_rows if row.topic_key == parsed.topic]
            user_rows = [row for row in user_rows if row.topic_key == parsed.topic]
        sort_key = lambda row: (
            bool(getattr(row, "pin", False)),
            bool(getattr(row, "handoff", False)),
            row.updated_at or datetime.min.replace(tzinfo=timezone.utc),
        )
        thread_rows.sort(key=sort_key, reverse=True)
        agent_rows.sort(key=sort_key, reverse=True)
        user_rows.sort(key=sort_key, reverse=True)
        # Each axis has a bounded contribution and is interleaved before truncation, so a busy
        # thread or personal axis cannot hide project/team memory or vice versa.
        rows = [
            row for pair in zip_longest(thread_rows, agent_rows, user_rows[:USER_AXIS_LIMIT]) for row in pair if row is not None
        ]
        return [
            {
                "id": row.id,
                "scope": row.scope,
                "entity_id": row.entity_id,
                "topic_key": row.topic_key,
                "titulo": row.titulo,
                "tipo": row.tipo,
                "contenido": row.contenido[:MEMORY_READ_DIGEST_CONTENT_LIMIT],
                "handoff": bool(getattr(row, "handoff", False)),
                "last_seen_at": row.last_seen_at,
                "review_after": row.review_after,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }
            for row in rows[: parsed.limit]
        ]
    if parsed.scope == "personal":
        entity_id = _personal_memory_entity(parsed, owner_id=owner_id, operation="read")
        # `topic` and `limit` are part of the query, not a filter applied afterwards: a bounded
        # digest that first loads the whole space and slices it is not a bound on what the
        # database reads, and the tool's `limit` would be formatting (T16).
        rows = memory.list_for_entity(
            session,
            scope="user",
            entity_id=entity_id,
            proyecto="default",
            owner_id=owner_id,
            topic_key=parsed.topic,
            limit=parsed.limit,
        )
        return [
            {field: getattr(row, field) for field in PERSONAL_MEMORY_READ_FIELDS}
            for row in rows
        ]
    entity_id = parsed.entity_id
    rows = memory.list_for_entity(session, scope=parsed.scope, entity_id=entity_id)
    if parsed.topic:
        rows = [row for row in rows if row.topic_key == parsed.topic]
    return [_customer_memory_projection(row) for row in rows[: parsed.limit]]


def _search_memory(session, args: MemorySearchArgs, *, trusted_thread_id: int | None, proyecto: str = "default", owner_id: int | None = None):
    parsed = args.root
    if parsed.scope == "own":
        if type(trusted_thread_id) is not int or trusted_thread_id <= 0:
            raise ToolValidationError("own memory search requires a positive trusted thread id")
        authorization = None if proyecto == memory.WRITABLE_PROYECTO else projects.agent_context(session, proyecto, owner_id=owner_id)
        memory_owner = authorization.owner_id if authorization is not None else None
        thread_rows = memory.hybrid_search(
            session,
            parsed.query,
            scope="panel",
            entity_id=memory.thread_memory_entity(trusted_thread_id),
            proyecto=proyecto,
            owner_id=memory_owner,
            top_k=parsed.limit,
        )
        agent_rows = memory.hybrid_search(
            session,
            parsed.query,
            scope="agent",
            entity_id=memory.agent_memory_entity(proyecto),
            proyecto=proyecto,
            owner_id=memory_owner,
            top_k=parsed.limit,
        )
        user_rows = []
        if type(owner_id) is int and owner_id > 0:
            user_rows = memory.hybrid_search(
                session, parsed.query, scope="user", entity_id=memory.user_memory_entity(owner_id),
                proyecto="default", owner_id=owner_id, top_k=USER_AXIS_LIMIT,
            )
        # MEM-3 ranks the qualifiers by fused score; the user axis is bounded by its own
        # budget instead of being interleaved, so personal memory cannot crowd out the rest
        # and the ranking the spec requires survives.
        rows = thread_rows + agent_rows + user_rows[:USER_AXIS_LIMIT]
        rows.sort(key=lambda row: row.get("score", 0), reverse=True)
        return [
            {**row, "contenido": row.get("contenido", "")[:MEMORY_SEARCH_CONTENT_LIMIT]}
            for row in rows[: parsed.limit]
        ]
    if parsed.scope == "personal":
        personal_entity = _personal_memory_entity(parsed, owner_id=owner_id, operation="search")
        rows = memory.hybrid_search(
            session, parsed.query, scope="user", entity_id=personal_entity, proyecto="default",
            owner_id=owner_id, top_k=parsed.limit,
        )
        return [
            {**row, "contenido": row.get("contenido", "")[:MEMORY_SEARCH_CONTENT_LIMIT]}
            for row in rows
        ]
    entity_id = parsed.entity_id
    rows = memory.hybrid_search(
        session,
        parsed.query,
        scope=parsed.scope,
        entity_id=entity_id,
        top_k=parsed.limit,
    )
    return [
        {**row, "contenido": row.get("contenido", "")[:MEMORY_SEARCH_CONTENT_LIMIT]}
        for row in rows
    ]


def _write_memory(session, args: MemoryWriteArgs, *, trusted_thread_id: int, proyecto: str = "default", owner_id: int | None = None):
    key = args.topic_key
    if args.visibility == "user" and (type(owner_id) is not int or owner_id <= 0):
        raise ToolValidationError("user memory requires a positive authenticated owner")
    try:
        if args.visibility == "user":
            authorization = None
            proyecto = "default"
            scope, entity_id = memory.visibility_target(
                args.visibility, thread_id=trusted_thread_id, proyecto="default", owner_id=owner_id
            )
            visibility = MemoryVisibility.GLOBAL
        else:
            authorization = None if proyecto == memory.WRITABLE_PROYECTO else projects.agent_context(session, proyecto, owner_id=owner_id)
            scope, entity_id = memory.visibility_target(
                args.visibility, thread_id=trusted_thread_id, proyecto=proyecto
            )
            visibility = args.visibility
        with session.begin_nested():
            row = memory.upsert(
                session,
                scope=scope,
                entity_id=entity_id,
                topic_key=key,
                proyecto=proyecto,
                owner_id=owner_id if args.visibility == "user" else None,
                tipo=memory.MemoryType(args.tipo),
                titulo=args.titulo,
                contenido=args.contenido,
                producer=memory.MemoryProducer.AGENT,
                origin_thread_id=str(trusted_thread_id),
                visibility=visibility,
                handoff=args.handoff,
                authorization=authorization,
            )
            relations.judge_memory_relations(session, row)
        return {"written": True, "id": row.id, "topic_key": key}
    except Exception as exc:
        logger.warning("assistant memory write degraded: %s", exc)
        return {"written": False, "degraded_reason": "Memory write unavailable", "topic_key": key}


def _owned_agent_memory_or_raise(session, memory_id: int, *, trusted_thread_id: int, proyecto: str, memory_owner: int | None):
    row = session.get(memory.Memory, memory_id)
    if row is None:
        raise ToolValidationError(f"memory {memory_id} is not owned by the assistant")
    owned_axes = {
        ("panel", memory.thread_memory_entity(trusted_thread_id)),
        ("agent", memory.agent_memory_entity(proyecto)),
    }
    if (
        row.proyecto != proyecto
        or row.owner_id != memory_owner
        or row.producer is not memory.MemoryProducer.AGENT
        or not row.topic_key.startswith("agent:")
        or (row.scope, row.entity_id) not in owned_axes
    ):
        raise ToolValidationError(f"memory {memory_id} is not owned by the assistant")
    return row


def _update_memory(session, args: MemoryUpdateArgs, *, trusted_thread_id: int, proyecto: str = "default", owner_id: int | None = None):
    authorization = None if proyecto == memory.WRITABLE_PROYECTO else projects.agent_context(session, proyecto, owner_id=owner_id)
    memory_owner = authorization.owner_id if authorization is not None else None
    _owned_agent_memory_or_raise(session, args.id, trusted_thread_id=trusted_thread_id, proyecto=proyecto, memory_owner=memory_owner)
    try:
        with session.begin_nested():
            row = memory.update(
                session,
                args.id,
                titulo=args.titulo,
                contenido=args.contenido,
                tipo=memory.MemoryType(args.tipo) if args.tipo is not None else None,
            )
        return {"updated": True, "id": row.id}
    except Exception as exc:
        logger.warning("assistant memory update degraded: %s", exc)
        return {"updated": False, "degraded_reason": "Memory update unavailable"}


def _delete_memory(session, args: MemoryDeleteArgs, *, trusted_thread_id: int, proyecto: str = "default", owner_id: int | None = None):
    authorization = None if proyecto == memory.WRITABLE_PROYECTO else projects.agent_context(session, proyecto, owner_id=owner_id)
    memory_owner = authorization.owner_id if authorization is not None else None
    _owned_agent_memory_or_raise(session, args.id, trusted_thread_id=trusted_thread_id, proyecto=proyecto, memory_owner=memory_owner)
    try:
        with session.begin_nested():
            row = memory.delete(session, args.id)
        return {"deleted": True, "id": row.id}
    except Exception as exc:
        logger.warning("assistant memory delete degraded: %s", exc)
        return {"deleted": False, "degraded_reason": "Memory delete unavailable"}


def _create_rule(session, args: RecipeArgs, *, owner_id=None, actor=None, execution_context=None):
    approved = _approved_automation_preconditions(execution_context)
    recipe = recipes.get_recipe(args.recipe_id)
    if recipe is None:
        raise ToolValidationError("unknown recipe")
    try:
        validated = recipe.validate_parameters(args.parameters)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    if args.recipe_id != approved["recipe_id"] or validated != approved["parameters"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    if callable(getattr(session, "scalar", None)):
        automation_installations.lock_recipe_installations_for_write(session)
        current = automation_installations.install_preconditions_snapshot(
            session, args.recipe_id, validated
        )
        if current != approved:
            raise ToolValidationError("preconditions are no longer satisfied")
    try:
        with _handler_savepoint(session):
            installation = automation_installations.install(
                session,
                args.recipe_id,
                args.parameters,
                actor="assistant",
                executor_origin=True,
            )
            if hasattr(session, "flush"):
                session.flush()
    except automation_installations.RecipeAlreadyInstalled as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except IntegrityError as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    return automation_installations.installation_snapshot(installation)


def _web_search(_session, args: WebSearchArgs):
    return websearch.search(args.query, limit=args.limit)


def _web_fetch(_session, args: WebFetchArgs):
    return webfetch.read_page(args.url)


PROJECT_PURPOSE_PREVIEW_CHARS = 100


def _project_projection(project):
    purpose = getattr(project, "purpose", "") or ""
    if len(purpose) > PROJECT_PURPOSE_PREVIEW_CHARS:
        purpose = purpose[: PROJECT_PURPOSE_PREVIEW_CHARS - 1] + "…"
    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name,
        "purpose": purpose,
        "created_at": project.created_at,
    }


def _project_list(session, args: ProjectListArgs, *, owner_id: int | None = None):
    return [_project_projection(project) for project in projects.list(session, owner_id=owner_id)[: args.limit]]


def _project_find(session, args: ProjectFindArgs, *, owner_id: int | None = None, _approval=None):
    result = projects.find(session, args.query, owner_id=owner_id, _approval=_approval)
    project = result.project
    projected = _project_projection(project) if project is not None and not isinstance(project, str) else project
    return {
        "project": projected,
        "candidates": result.candidates,
        "requires_approval": result.requires_approval,
    }


def _project_create(
    session, args: ProjectCreateArgs, *, owner_id: int | None = None,
    _approval=None, actor=None, execution_context=None,
):
    approved = _approved_project_create_preconditions(execution_context)
    owner = _handler_owner_id(owner_id, actor)
    if (
        projects.normalize_slug(args.slug) != approved["slug"]
        or args.name.strip() != approved["name"]
        or projects.normalize(args.purpose) != approved["purpose"]
    ):
        raise ToolValidationError("preconditions are no longer satisfied")
    purpose_embedding = None
    if callable(getattr(session, "scalar", None)):
        purpose_embedding = projects.embed_purpose(args.purpose)
        projects.lock_project_namespace_for_write(session)
        current = projects.create_conflict_snapshot(
            session, args.slug, args.name, args.purpose,
            owner_id=owner, purpose_embedding=purpose_embedding,
        )
        if current != approved:
            raise ToolValidationError("preconditions are no longer satisfied")
    service_approval = _approval
    if purpose_embedding is not None:
        service_approval = projects._ApprovedProjectDecision(
            operation=_approval.operation if _approval is not None else "create",
            decision=_approval.decision if _approval is not None else {},
            purpose_embedding=purpose_embedding,
        )
    try:
        with _handler_savepoint(session):
            result = projects.create(
                session, args.slug, args.name, args.purpose,
                owner_id=owner, _approval=service_approval,
            )
            if hasattr(session, "flush"):
                session.flush()
    except (projects.ProjectSlugConflictError, IntegrityError) as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    return result


def _project_rename(
    session, args: ProjectRenameArgs, *, owner_id: int | None = None,
    actor=None, execution_context=None,
):
    approved = _approved_project_rename_preconditions(execution_context)
    owner = _handler_owner_id(owner_id, actor)
    normalized_slug = projects.normalize_slug(args.project)
    if normalized_slug != approved["project"]["slug"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    new_name = args.name.strip()
    if not new_name:
        raise ToolValidationError("project name cannot be empty")
    target_alias = projects.normalize(new_name)
    if target_alias != approved["target_alias"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    if callable(getattr(session, "scalar", None)):
        projects.lock_project_namespace_for_write(session)
        try:
            row = projects.lock_project_for_write(session, args.project, owner_id=owner)
        except ValueError as exc:
            raise ToolValidationError("preconditions are no longer satisfied") from exc
        current = projects.rename_preconditions_snapshot(session, row, args.name)
        if current != approved:
            raise ToolValidationError("preconditions are no longer satisfied")
    try:
        with _handler_savepoint(session):
            result = projects.rename(session, args.project, args.name, owner_id=owner)
            if hasattr(session, "flush"):
                session.flush()
    except (projects.ProjectAliasConflictError, IntegrityError) as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except ValueError as exc:
        if "already exists" in str(exc):
            raise ToolValidationError("preconditions are no longer satisfied") from exc
        raise ToolValidationError(str(exc)) from exc
    return result


def _project_archive(
    session, args: ProjectArchiveArgs, *, owner_id: int | None = None,
    actor=None, execution_context=None,
):
    approved = _approved_project_archive_preconditions(execution_context)
    owner = _handler_owner_id(owner_id, actor)
    normalized_slug = projects.normalize_slug(args.project)
    if normalized_slug == "default":
        raise ToolValidationError("default project cannot be archived")
    if normalized_slug != approved["project"]["slug"]:
        raise ToolValidationError("preconditions are no longer satisfied")
    if callable(getattr(session, "scalar", None)):
        projects.lock_project_namespace_for_write(session)
        try:
            row = projects.lock_project_for_write(session, args.project, owner_id=owner)
        except ValueError as exc:
            raise ToolValidationError("preconditions are no longer satisfied") from exc
        if row.slug == "default":
            raise ToolValidationError("default project cannot be archived")
        if projects.archive_preconditions_snapshot(row) != approved:
            raise ToolValidationError("preconditions are no longer satisfied")
    try:
        with _handler_savepoint(session):
            result = projects.archive(session, args.project, owner_id=owner)
            if hasattr(session, "flush"):
                session.flush()
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    return result


def _project_merge(
    session, args: ProjectMergeArgs, *, owner_id: int | None = None,
    actor=None, execution_context=None,
):
    approved = _approved_project_merge_preconditions(execution_context)
    owner = _handler_owner_id(owner_id, actor)
    source_slug = projects.normalize_slug(args.source)
    target_slug = projects.normalize_slug(args.target)
    if source_slug == target_slug:
        raise ToolValidationError("cannot merge a project into itself")
    if (
        source_slug != approved["source"]["slug"]
        or target_slug != approved["target"]["slug"]
    ):
        raise ToolValidationError("preconditions are no longer satisfied")
    if source_slug == "default":
        raise ToolValidationError("default project cannot be merged away")
    if callable(getattr(session, "scalar", None)):
        projects.lock_project_namespace_for_write(session)
        try:
            locked = projects._lock_projects(
                session, source_slug, target_slug, owner_id=owner, refresh=True
            )
        except ValueError as exc:
            raise ToolValidationError("preconditions are no longer satisfied") from exc
        source_row, target_row = locked[source_slug], locked[target_slug]
        if source_row.slug == "default":
            raise ToolValidationError("default project cannot be merged away")
        current = projects.merge_preconditions_snapshot(
            session, source_row, target_row, lock=True
        )
        if current != approved:
            raise ToolValidationError("preconditions are no longer satisfied")
    try:
        with _handler_savepoint(session):
            result = projects.merge(
                session, args.source, args.target, owner_id=owner
            )
            if hasattr(session, "flush"):
                session.flush()
    except projects.ProjectAliasConflictError as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except IntegrityError as exc:
        raise ToolValidationError("preconditions are no longer satisfied") from exc
    except ValueError as exc:
        message = str(exc)
        if message.startswith("merge conflict") or message.startswith("project alias"):
            raise ToolValidationError("preconditions are no longer satisfied") from exc
        raise ToolValidationError(message) from exc
    return result


def _list_project_files(session, args: ProjectListFilesArgs, *, owner_id: int | None = None, proyecto: str = "default", project_id: int | None = None):
    slug = proyecto if isinstance(proyecto, str) and proyecto and proyecto != "default" else None
    project = project_files.owned_project(session, owner_id, project_id=project_id, slug=slug)
    if project is None:
        raise ToolValidationError("no accessible project for project files")
    rows = project_files.list_project_files(session, project.id)[: args.limit]
    return {
        "project": project.slug,
        "files": [
            {
                "id": row.id,
                "filename": row.filename,
                "content_type": row.content_type,
                "size": row.size,
                "status": row.status,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


def _read_project_file(session, args: ProjectReadFileArgs, *, owner_id: int | None = None, proyecto: str = "default", project_id: int | None = None):
    slug = proyecto if isinstance(proyecto, str) and proyecto and proyecto != "default" else None
    project = project_files.owned_project(session, owner_id, project_id=project_id, slug=slug)
    if project is None:
        raise ToolValidationError("no accessible project for project files")
    row = project_files.get_project_file(session, project.id, args.file_id)
    if row is None:
        raise ToolValidationError("project file not found")
    page = project_files.read_file_text(row, offset=args.offset, limit=args.limit)
    return {
        "file_id": row.id,
        "filename": row.filename,
        **{key: page[key] for key in ("kind", "chars", "offset", "next_offset", "truncated", "limit") if key in page},
        "text": page.get("text", ""),
    }


def _view_image(session, args: ViewImageArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None, proyecto: str = "default", project_id: int | None = None):
    """Return an image handle; the harness turns it into a vision part (S5)."""
    from app.config import get_settings

    if args.source == "project":
        slug = proyecto if isinstance(proyecto, str) and proyecto and proyecto != "default" else None
        project = project_files.owned_project(session, owner_id, project_id=project_id, slug=slug)
        if project is None:
            raise ToolValidationError("no accessible project for project files")
        row = project_files.get_project_file(session, project.id, args.id)
        if row is None:
            raise ToolValidationError("project file not found")
        if project_files.read_file_text(row)["kind"] != "image":
            raise ToolValidationError("project file is not a viewable image")
        mime, filename, size = row.content_type, row.filename, row.size
    else:
        if type(trusted_thread_id) is not int or trusted_thread_id <= 0:
            raise ToolValidationError("thread images require an authenticated chat thread")
        row = session.get(AssistantAttachment, args.id)
        if row is None or row.thread_id != trusted_thread_id or row.deleted_at is not None:
            raise ToolValidationError("thread image not found")
        if row.kind != "image":
            raise ToolValidationError("attachment is not a viewable image")
        mime, filename, size = row.content_type, row.filename, row.size
    if size > get_settings().assistant_attachment_max_image_bytes:
        raise ToolValidationError("image exceeds the vision size limit")
    return {"image": {"source": args.source, "id": args.id, "filename": filename, "mime": mime}}


def _resolve_project_file_target(session, thread_id: int | None, owner_id: int | None):
    from sqlalchemy import select
    from app.models import Project, User

    thread = assistant_artifacts.owned_thread(session, thread_id, owner_id)
    if thread is None:
        raise ToolValidationError("no accessible chat thread for project files")
    slug = projects.normalize_slug(thread.proyecto) if thread.proyecto else ""
    project = session.scalar(select(Project).where(
        Project.slug == slug, Project.owner_id == thread.user_id,
    )) if slug and slug != "default" else None
    owner = session.get(User, thread.user_id)
    if project is None or owner is None:
        raise ToolValidationError("thread has no project; use artifact.save for a thread deliverable")
    return project, owner, thread


def _text_project_file_kind(filename: str, content_type: str | None, size: int) -> str:
    from pathlib import Path

    if Path(filename).suffix.lower() not in {".md", ".txt", ".csv"}:
        raise ToolValidationError("project file writes support text files only (.md, .txt, .csv)")
    try:
        return project_files.allowed_project_file(filename, content_type, size)
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc


_PROJECT_FILE_REPLACEMENT_PREVIEW = 80


def _replacement_preview(text: str) -> str:
    escaped = text.replace("\r", "\\r").replace("\n", "\\n")
    if len(escaped) > _PROJECT_FILE_REPLACEMENT_PREVIEW:
        escaped = escaped[: _PROJECT_FILE_REPLACEMENT_PREVIEW - 1] + "…"
    return repr(escaped)


def _read_stored_project_file(row) -> bytes:
    from pathlib import Path

    try:
        return Path(row.stored_path).read_bytes()
    except FileNotFoundError as exc:
        raise ToolValidationError("stored project file content is unavailable") from exc


def _apply_project_file_replacements(row, previous_bytes: bytes, replacements) -> bytes:
    try:
        text = previous_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolValidationError(
            f"stored content of {row.filename} (file_id {row.id}) is not UTF-8 text; rewrite it with content"
        ) from exc
    location = f"{row.filename} (file_id {row.id})"
    for index, replacement in enumerate(replacements, start=1):
        occurrences = text.count(replacement.old_text)
        preview = _replacement_preview(replacement.old_text)
        if occurrences == 0:
            raise ToolValidationError(
                f"replacement {index} failed for {location}: target text not found: {preview}"
            )
        if occurrences > 1:
            raise ToolValidationError(
                f"replacement {index} failed for {location}: target text is ambiguous ({occurrences} matches): {preview}"
            )
        text = text.replace(replacement.old_text, replacement.new_text, 1)
    if not text:
        raise ToolValidationError(f"replacements for {location} would leave the file empty")
    return text.encode("utf-8")


def _save_project_file(session, args: ProjectFileSaveArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None):
    from sqlalchemy import select
    from app.models import ProjectFolder
    from app.services.audit import record_audit

    project, owner, _thread = _resolve_project_file_target(session, trusted_thread_id, owner_id)
    content = args.content.encode("utf-8")
    _text_project_file_kind(args.filename, None, len(content))
    folder_id = None
    if args.folder is not None:
        folder = session.scalar(select(ProjectFolder).where(
            ProjectFolder.project_id == project.id,
            ProjectFolder.name == args.folder,
            ProjectFolder.parent_id.is_(None),
        ))
        if folder is None:
            raise ToolValidationError("project folder not found")
        folder_id = folder.id
    row = project_files.store_project_file(session, project, owner, args.filename, None, content, folder_id=folder_id)
    record_audit(session, actor="assistant", action="project_file.assistant_saved", entity="project_file",
                 entity_id=str(row.id), after={"project_id": project.id, "filename": row.filename,
                                               "size": row.size, "folder_id": row.folder_id})
    session.flush()
    return {"file_id": row.id, "filename": row.filename, "size": row.size,
            "content_type": row.content_type, "folder": args.folder}


def _update_project_file(session, args: ProjectFileUpdateArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None):
    import hashlib
    from pathlib import Path
    from app.services.audit import record_audit

    project, _owner, thread = _resolve_project_file_target(session, trusted_thread_id, owner_id)
    # This tool rewrites the stored bytes itself, so it asks the shared layer's rule before
    # touching anything: an archived project is read-only for every writer, not just for
    # the panel routes that call the service functions (S5/S7).
    project_files.require_writable_project(project)
    row = project_files.get_project_file(session, project.id, args.file_id)
    if row is None:
        raise ToolValidationError("project file not found")
    if row.source_artifact_root_id is not None:
        raise ToolValidationError("project file is published from an artifact; use artifact.update")
    previous_bytes = None
    if args.content is not None:
        content = args.content.encode("utf-8")
    else:
        previous_bytes = _read_stored_project_file(row)
        content = _apply_project_file_replacements(row, previous_bytes, args.replacements)
    _text_project_file_kind(row.filename, row.content_type, len(content))
    previous_sha256 = row.sha256
    sha256 = hashlib.sha256(content).hexdigest()
    changed = sha256 != previous_sha256
    backup_row = None
    if changed:
        if previous_bytes is None:
            previous_bytes = _read_stored_project_file(row)
        file_path = Path(row.filename)
        backup_filename = assistant_artifacts.safe_artifact_filename(
            f"{file_path.stem}.bak{file_path.suffix}"
        )
        try:
            backup_row, _backup_changed = assistant_artifacts.save_or_append(
                session, thread, backup_filename, previous_bytes, actor="assistant"
            )
        except ValueError as exc:
            raise ToolValidationError(str(exc)) from exc
        Path(row.stored_path).write_bytes(content)
        row.size = len(content)
        row.sha256 = sha256
        record_audit(session, actor="assistant", action="project_file.assistant_updated", entity="project_file",
                     entity_id=str(row.id), after={"project_id": project.id, "file_id": row.id,
                                                   "filename": row.filename, "size": row.size,
                                                   "previous_sha256": previous_sha256, "sha256": sha256,
                                                   "backup_artifact_id": backup_row.id})
        session.flush()
    return {"file_id": row.id, "filename": row.filename, "size": row.size, "changed": changed,
            **({"backup_artifact_id": backup_row.id} if backup_row is not None else {})}


def _save_artifact(session, args: ArtifactSaveArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None):
    thread = assistant_artifacts.owned_thread(session, trusted_thread_id, owner_id)
    if thread is None:
        raise ToolValidationError("no accessible chat thread for artifacts")
    try:
        row, changed = assistant_artifacts.save_or_append(session, thread, args.filename, args.content, actor="assistant")
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    assistant_artifacts.publish_artifact(session, thread, row, actor="assistant")
    return {
        "artifact_id": row.id,
        "root_id": row.root_id,
        "version": row.version,
        "changed": changed,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "download_path": f"/panel/api/chat/threads/{row.thread_id}/artifacts/{row.id}/download",
    }


def _artifact_pdf(session, args: ArtifactPdfArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None):
    from app.services.reports import render_report_pdf

    thread = assistant_artifacts.owned_thread(session, trusted_thread_id, owner_id)
    if thread is None:
        raise ToolValidationError("no accessible chat thread for artifacts")
    content = render_report_pdf(args)
    filename = assistant_artifacts.safe_artifact_filename(args.filename)
    try:
        row, changed = assistant_artifacts.save_or_append(session, thread, filename, content, actor="assistant")
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    assistant_artifacts.publish_artifact(session, thread, row, actor="assistant")
    return {
        "artifact_id": row.id,
        "root_id": row.root_id,
        "version": row.version,
        "changed": changed,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "download_path": f"/panel/api/chat/threads/{row.thread_id}/artifacts/{row.id}/download",
    }


def _update_artifact(session, args: ArtifactUpdateArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None):
    """Append the next revision of one artifact the assistant produced in its own thread."""
    thread = assistant_artifacts.owned_thread(session, trusted_thread_id, owner_id)
    if thread is None:
        raise ToolValidationError("no accessible chat thread for artifacts")
    row = assistant_artifacts.get_artifact(session, thread.id, args.artifact_id)
    if row is None:
        raise ToolValidationError("artifact not found")
    try:
        revision, changed = assistant_artifacts.append_revision(session, thread, row, args.content, actor="assistant")
    except ValueError as exc:
        raise ToolValidationError(str(exc)) from exc
    assistant_artifacts.publish_artifact(session, thread, revision, actor="assistant")
    return {
        "artifact_id": revision.id,
        "root_id": revision.root_id,
        "version": revision.version,
        "filename": revision.filename,
        "content_type": revision.content_type,
        "size": revision.size,
        "changed": changed,
        "download_path": f"/panel/api/chat/threads/{revision.thread_id}/artifacts/{revision.id}/download",
    }


def _delete_artifact(session, args: ArtifactDeleteArgs, *, owner_id: int | None = None, trusted_thread_id: int | None = None):
    """Hard-delete one artifact and all of its versions in the assistant's own thread."""
    thread = assistant_artifacts.owned_thread(session, trusted_thread_id, owner_id)
    if thread is None:
        raise ToolValidationError("no accessible chat thread for artifacts")
    summary = assistant_artifacts.delete_artifact(session, thread.id, args.artifact_id)
    if summary is None:
        raise ToolValidationError("artifact not found")
    return summary


def _assistant_capabilities(
    _session,
    _args: CapabilitiesArgs,
    *,
    role: str | None = None,
    whitelist: set[str] | frozenset[str] | None = None,
):
    from app.services.prompts import load_assistant_config

    global_whitelist = load_assistant_config(role=role).tools_whitelist
    # Direct callers without turn context retain the historical global catalog.
    tool_names = global_whitelist if whitelist is None else [
        name for name in global_whitelist if name in whitelist
    ]
    lines = []
    for name in tool_names:
        definition = TOOL_REGISTRY[name]
        access = "read-only" if definition.read_only else "write"
        lines.append(f"{name} — {definition.description} ({access})")
    return {
        "tool_count": len(tool_names),
        # The scope header only holds when the turn actually supplied its catalog; a direct
        # caller falls back to the global list, where claiming this turn's scope would lie.
        "capabilities": ("Available in this turn's scope:\n" if whitelist is not None else "")
        + "\n".join(lines),
    }


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    args_model: type[BaseModel]
    read_only: bool
    handler: Callable[[Any, BaseModel], Any]
    description: str
    tier: Literal["default", "opt_in"]
    external_io: bool = False
    # Omitted, a definition stays fail-closed: a read-only tool resolves to READ_ONLY (the flag and
    # the class are one claim, checked below) and every other tool to APPROVED_WRITE, which then
    # refuses to build without a justification. A write has to say which class it is; a read cannot
    # claim another one.
    approval: ApprovalClass | None = None
    # One line of operator-facing prose: why this tool is approved, or why it is not. Required for
    # every tool that is not read-only, refused on one that is.
    justification: str = ""
    # A low-risk write may only reach rows this assistant produced inside the authenticated thread.
    # Unpaused it still keeps the pause without a thread: `nodes` has no scope to bound it to.
    self_scoped: bool = False

    def __post_init__(self) -> None:
        if self.approval is None:
            object.__setattr__(
                self, "approval", ApprovalClass.READ_ONLY if self.read_only else ApprovalClass.APPROVED_WRITE
            )
        if self.read_only is not (self.approval is ApprovalClass.READ_ONLY):
            raise ValueError(f"{self.name}: approval class {self.approval.value} contradicts read_only={self.read_only}")
        if self.read_only and self.justification:
            raise ValueError(f"{self.name}: a read-only tool is never approved, so it carries no justification")
        if not self.read_only and not self.justification.strip():
            raise ValueError(f"{self.name}: every write declares why it is approved or not")
        if self.self_scoped and self.approval is not ApprovalClass.LOW_RISK_WRITE:
            raise ValueError(f"{self.name}: only a low-risk write can be self-scoped")

    @property
    def write(self) -> bool:
        return not self.read_only

    def schema(self) -> dict:
        return self.args_model.model_json_schema()


TOOL_REGISTRY: dict[str, ToolDefinition] = {
    "assistant.capabilities": ToolDefinition("assistant.capabilities", CapabilitiesArgs, True, _assistant_capabilities, "List the assistant's own available tools and their purpose.", tier="default"),
    "customers.search": ToolDefinition("customers.search", SearchArgs, True, _search_customers, "Search customer records. Use offset to page forward through results.", tier="default"),
    "customers.list": ToolDefinition("customers.list", SearchArgs, True, _search_customers, "List customer records. Use offset to page forward through results.", tier="default"),
    "conversations.search": ToolDefinition("conversations.search", QueryArgs, True, _search_conversations, "Search panel conversations.", tier="default"),
    "conversations.list": ToolDefinition("conversations.list", QueryArgs, True, _search_conversations, "List panel conversations.", tier="default"),
    "conversations.get": ToolDefinition("conversations.get", ConversationGetArgs, True, _get_conversation, "Read one conversation's operational detail: customer link, state, version, responsible operator, summary preview and the 24h reply window (open flag, latest inbound id/timestamp, expiry). Use the version and reply window before proposing conversation writes.", tier="default"),
    "conversations.failed_messages": ToolDefinition("conversations.failed_messages", FailedMessagesArgs, True, _failed_messages, "List outbound messages whose current delivery_status is failed, optionally filtered by conversation_id or customer_id and by business-timezone calendar days (date_from/date_to inclusive) or a rolling since_hours window (never both). attempt_at is last_attempt_at with created_at fallback for legacy rows; it is not a full attempt history. retryable means the message is currently eligible for conversations.retry_message: failed ordinary text message in a human conversation inside the open 24h reply window, with a verifiable original recipient equal to the conversation phone and a non-archived, non-merged customer; templates, media messages and unknown delivery outcomes are not retryable; has_more flags additional results.", tier="default"),
    "conversations.set_state": ToolDefinition(
        "conversations.set_state",
        ConversationSetStateArgs,
        False,
        _set_conversation_state_tool,
        "Change a customer conversation's state among the canonical states bot, human and closed. Legal transitions: bot -> human; human -> bot or closed; closed -> bot. Setting human takes over the conversation for the operator inbox and auto-assigns the acting operator when it is unassigned, setting `responsible_id` to the acting operator; setting bot returns control to the assistant and clears `responsible_id` only when it equals the acting operator's own assignment. State and version preconditions are revalidated at execution. It only changes the conversation state (and `responsible_id` as described) and never sends any message to the customer; messaging is separate and not available here.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes the state of a customer conversation every operator can see.",
    ),
    "conversations.assign": ToolDefinition(
        "conversations.assign",
        ConversationAssignArgs,
        False,
        _assign_conversation_tool,
        "Assign a customer conversation to an eligible responsible user. For conversations the responsible must be an active operator; a non-admin operator may assign only themself and clear only their own assignment, and responsible_id null clears the assignment. State, version and 24h reply-window preconditions are revalidated at execution. It only changes responsible_id and never sends any message to the customer.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Assigns a customer conversation every operator can see to an operator.",
    ),
    "conversations.reply": ToolDefinition(
        "conversations.reply",
        ConversationReplyArgs,
        False,
        _reply_conversation_tool,
        "Send a text message from the operator inbox to the customer of a HUMAN conversation inside the open 24h reply window; archived or merged customers are refused and require an explicit unarchive or a new verified send. It creates one outbound text message and delivers it to the phone approved with the proposal. State, version, reply window and recipient preconditions are revalidated at execution; a changed recipient is never used silently and no other message is sent.",
        tier="opt_in",
        external_io=True,
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Sends a real WhatsApp text message to a customer from the operator inbox.",
    ),
    "conversations.retry_message": ToolDefinition(
        "conversations.retry_message",
        ConversationRetryMessageArgs,
        False,
        _retry_conversation_message_tool,
        "Retry delivery of one failed outbound ordinary text message in a HUMAN conversation inside the open 24h reply window. Only eligible failed text messages are retried: templates are never retried here (send a new template message through the approved template flow) and media messages are not retried; the original recipient must be verifiable and still equal to the conversation phone (a changed or unknown recipient invalidates the retry and requires a new verified send); archived customers must be unarchived explicitly before retrying and merged customers require a new send. An unknown delivery outcome is not a confirmed failure and is never resent. It resends the stored message to the conversation phone approved with the proposal; state, version, reply window, message state, attempt generation and recipient preconditions are revalidated at execution, so a stale approval must be regenerated. Replaying an already executed request returns the recorded outcome without a second send, and only the message's last attempt is known, not a full attempt history.",
        tier="opt_in",
        external_io=True,
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Resends a real WhatsApp message to a customer from the operator inbox.",
    ),
    "appointments.upcoming": ToolDefinition("appointments.upcoming", AppointmentArgs, True, _upcoming_appointments, "List upcoming appointments.", tier="default"),
    "customers.operational_history": ToolDefinition("customers.operational_history", OperationalHistoryArgs, True, _operational_history, "Read one customer's cases (including closed) and appointments (including past).", tier="default"),
    "customers.create": ToolDefinition(
        "customers.create",
        CustomerCreateArgs,
        False,
        _create_customer,
        "Create a customer record from a phone number. Rejects a phone already in use and returns the created record.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Creates a customer record every operator can see.",
    ),
    "customers.update": ToolDefinition(
        "customers.update",
        CustomerUpdateArgs,
        False,
        _update_customer,
        "Update a customer's profile fields (name, email, comuna, address). Only the provided fields are written; blank values are rejected.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes the profile of a customer every operator can see.",
    ),
    "customers.set_state": ToolDefinition(
        "customers.set_state",
        CustomerSetStateArgs,
        False,
        _set_customer_state,
        "Change a customer's lifecycle state. Invalid transitions and closing with open cases or booked visits are rejected.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes the lifecycle state of a customer every operator can see.",
    ),
    "customers.archive": ToolDefinition(
        "customers.archive",
        CustomerIdArgs,
        False,
        _archive_customer,
        "Archive a customer record. Archiving an already archived customer keeps its first archive timestamp.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Archives a customer record every operator can see.",
    ),
    "customers.unarchive": ToolDefinition(
        "customers.unarchive",
        CustomerIdArgs,
        False,
        _unarchive_customer,
        "Restore an archived customer record to the active list.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Restores an archived customer record every operator can see.",
    ),
    "customers.merge_preview": ToolDefinition(
        "customers.merge_preview",
        CustomerMergeArgs,
        True,
        _merge_preview_customer,
        "Preview merging one customer into another: returns the survivor, moved activity counts, memory conflicts, and scalar conflicts without changing data.",
        tier="default",
    ),
    "customers.merge": ToolDefinition(
        "customers.merge",
        CustomerMergeArgs,
        False,
        _merge_customer,
        "Merge one customer into another, moving activity, notes, equipment, visits, cases, conversations, and memories. The loser becomes a tombstone and leaves every list.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Merges one customer into another: the loser becomes a tombstone and leaves every list.",
    ),
    "cases.list": ToolDefinition("cases.list", CasesArgs, True, _open_cases, "List open cases.", tier="default"),
    "cases.get": ToolDefinition("cases.get", CaseGetArgs, True, _get_case, "Read one case's full operational detail: extended summary, amount, relevant dates, evaluation, emergency acknowledgement, archive state and responsible. evaluation_started_by and ack_by are raw historical strings or null, never user objects.", tier="default"),
    "cases.create": ToolDefinition(
        "cases.create",
        CaseCreateArgs,
        False,
        _create_case,
        "Create a manual open case for an existing customer_id with a required service (non-empty, max 100) and optional summary (max 6000), with optional CLP amount (integer >= 0; omitted or null leaves it unset, 0 stores zero). The case has no conversation and does not start evaluation; use cases.start_evaluation to formally start evaluation.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Creates a case every operator can see.",
    ),
    "cases.update": ToolDefinition(
        "cases.update",
        CaseUpdateArgs,
        False,
        _update_case_tool,
        "Update a case's stored fields: status, priority, responsible_id and/or amount; at least one field is required and only provided fields are written. status accepts canonical statuses (abierto, pendiente, en_evaluacion, escalado, cerrado, closed, finalizado, cancelado) and changes stored state only: status 'en_evaluacion' does NOT start an evaluation (use cases.start_evaluation); status 'escalado' does NOT hand off to an operator and no handoff tool exists, so report the limitation instead of simulating a handoff; priority accepts baja, media, alta, urgente and 'urgente' does NOT mark the case as an emergency. amount is a CLP integer >= 0: omitted keeps the stored amount, explicit null clears it, 0 sets zero. responsible_id must be an active admin, operador or tecnico eligible for cases: omitted keeps it, explicit null clears it.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes a case every operator can see.",
    ),
    "cases.archive": ToolDefinition(
        "cases.archive",
        CaseGetArgs,
        False,
        _archive_case_tool,
        "Archive a case; only closed cases can be archived. Returns the updated case projection.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Archives a closed case every operator can see.",
    ),
    "cases.unarchive": ToolDefinition(
        "cases.unarchive",
        CaseGetArgs,
        False,
        _unarchive_case_tool,
        "Restore an archived case; only archived cases can be unarchived. Returns the updated case projection.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Restores an archived case every operator can see.",
    ),
    "cases.ack": ToolDefinition(
        "cases.ack",
        CaseGetArgs,
        False,
        _ack_case_tool,
        "Acknowledge an open emergency case pending team acknowledgement: records acknowledged_at and the raw ack_by string, audits the actor and does not change status. Only open emergency cases not yet acknowledged by the team (including legacy customer_reply placeholders) can be acknowledged.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Acknowledges an emergency case every operator can see.",
    ),
    "cases.start_evaluation": ToolDefinition(
        "cases.start_evaluation",
        CaseGetArgs,
        False,
        _start_evaluation_tool,
        "Start a case's evaluation formally: records evaluation_started_at and the raw evaluation_started_by string, audits case.evaluation_started and recalculates the customer state. Only open cases that have not started evaluation can start; unlike cases.update(status='en_evaluacion') this runs the full evaluation operation.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Starts a case evaluation every operator can see and recalculates the customer state.",
    ),
    "users.assignable": ToolDefinition("users.assignable", AssignableUsersArgs, True, _assignable_users, "List active users assignable as responsible for a domain ('cases' or 'conversations'): id, username, name when present and role. The server decides eligibility from the domain and the authenticated actor; there is no role argument. Returns no emails or private data.", tier="default"),
    # Embedding is local (fastembed/ONNX, CPU-bound), not network I/O; cold model load is unbounded.
    "kb.retrieve": ToolDefinition("kb.retrieve", KbArgs, True, _retrieve_kb, "Retrieve grounded knowledge-base results.", tier="default", external_io=True),
    "kb.propose_document": ToolDefinition(
        "kb.propose_document",
        KbProposeDocumentArgs,
        False,
        _propose_kb_document,
        "Add one knowledge document to the corpus the WhatsApp bot answers from. A customer-visible document changes customer answers on the next inbound turn; an internal one is readable by the assistant only.",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Adds a document the WhatsApp bot answers customers from, so the next inbound turn changes.",
    ),
    "chatbot.simulate": ToolDefinition(
        "chatbot.simulate",
        ChatbotSimulateArgs,
        False,
        _chatbot_simulate,
        "Run up to six customer turns through the real chatbot brain without delivering replies.",
        tier="default",
        external_io=True,
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Runs customer turns through the real chatbot brain and spends the provider budget.",
    ),
    "chatbot.eval_regression": ToolDefinition(
        "chatbot.eval_regression",
        ChatbotEvalRegressionArgs,
        False,
        _chatbot_eval_regression,
        "Run deterministic gates and the rubric judge for up to three corpus scenarios against a named baseline; measured conversations appear in the operator inbox.",
        tier="default",
        external_io=True,
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Runs the judge and leaves measured conversations in the operator inbox.",
    ),
    "memory.read": ToolDefinition("memory.read", MemoryArgs, True, _read_memory, "Read scoped memory.", tier="default"),
    "memory.search": ToolDefinition("memory.search", MemorySearchArgs, True, _search_memory, "Search scoped memory.", tier="default"),
    "memory.write": ToolDefinition(
        "memory.write", MemoryWriteArgs, False, _write_memory,
        "Write memory; global across threads by default.", tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Creates an agent-authored memory row the same turn can read back and correct.",
    ),
    "memory.update": ToolDefinition(
        "memory.update", MemoryUpdateArgs, False, _update_memory,
        "Update an agent-authored memory.", tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Rewrites only a row this assistant authored inside its own scope.",
    ),
    "memory.delete": ToolDefinition(
        "memory.delete", MemoryDeleteArgs, False, _delete_memory,
        "Delete an agent-authored memory.", tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Deletes only a row this assistant authored inside its own scope.",
    ),
    "dashboard.summary": ToolDefinition("dashboard.summary", KpiArgs, True, _kpis, "Read the operational dashboard summary.", tier="default"),
    "analytics.chatbot_metrics": ToolDefinition("analytics.chatbot_metrics", ChatbotMetricsArgs, True, _chatbot_metrics, "Read chatbot performance metrics for a bounded time window.", tier="default"),
    "analytics.chatbot_conversations": ToolDefinition("analytics.chatbot_conversations", ChatbotConversationsArgs, True, _chatbot_conversations, "List the conversations that tripped a chatbot failure signal in a bounded window.", tier="default"),
    "conversations.transcript": ToolDefinition("conversations.transcript", ConversationTranscriptArgs, True, _conversation_transcript, "Read one conversation's bounded transcript and events.", tier="default"),
    "settings.update": ToolDefinition(
        "settings.update",
        SettingsUpdateArgs,
        False,
        _update_setting,
        "Propose a live chatbot settings change for approval, then apply it. Valid keys: " + ", ".join(sorted(ASSISTANT_WRITABLE_SETTINGS)),
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes the live WhatsApp bot's answers for every customer conversation.",
    ),
    "settings.read": ToolDefinition(
        "settings.read",
        SettingsReadArgs,
        True,
        _read_setting,
        "Read the current effective value of the assistant-writable chatbot settings (the stored value, or the built-in default when unset). Pass key to read one setting, or omit it for every readable key. Never writes: changes go through settings.update. Valid keys: "
        + ", ".join(sorted(ASSISTANT_WRITABLE_SETTINGS)),
        tier="default",
    ),
    "settings.revert": ToolDefinition(
        "settings.revert",
        SettingsRevertArgs,
        False,
        _revert_setting,
        "Revert an assistant-writable chatbot setting to an audited version (0 restores the built-in default).",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes the live WhatsApp bot's settings for every customer conversation.",
    ),
    "web.search": ToolDefinition("web.search", WebSearchArgs, True, _web_search, "Search the bounded web adapter.", tier="opt_in", external_io=True),
    "web.fetch": ToolDefinition("web.fetch", WebFetchArgs, True, _web_fetch, "Read one public http(s) page as bounded citable text.", tier="opt_in", external_io=True),
    "automation.create_rule": ToolDefinition(
        "automation.create_rule",
        RecipeArgs,
        False,
        _create_rule,
        "Install an automation recipe inactive (configuration only); manual activation is separate. Valid recipe_id values: " + ", ".join(recipes.RECIPES),
        tier="opt_in",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Installs an inactive automation configuration; the panel activates it explicitly.",
    ),
    "project.list": ToolDefinition("project.list", ProjectListArgs, True, _project_list, "List project namespaces.", tier="default"),
    "project.find": ToolDefinition("project.find", ProjectFindArgs, True, _project_find, "Find a project namespace.", tier="default"),
    "list_project_files": ToolDefinition("list_project_files", ProjectListFilesArgs, True, _list_project_files, "List the current project's stored files.", tier="default"),
    "read_project_file": ToolDefinition("read_project_file", ProjectReadFileArgs, True, _read_project_file, "Read one project file's exact extracted text. For a large file, page it with offset/limit and continue from the returned next_offset.", tier="default"),
    "project_file.save": ToolDefinition(
        "project_file.save", ProjectFileSaveArgs, False, _save_project_file,
        "Save a text file in the current project. The operator's own project folder bounds it; the panel can delete it.",
        tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE,
        justification="Creates a text file in the operator's own project, which the panel can delete.",
    ),
    "project_file.update": ToolDefinition(
        "project_file.update", ProjectFileUpdateArgs, False, _update_project_file,
        "Update an existing text file in the current project. Send either content with the complete file or replacements with unique old_text/new_text pairs for a targeted change; the previous bytes are kept as a .bak sibling of the file.",
        tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE,
        justification="Rewrites a file in the operator's own project after backing it up as a .bak sibling.",
    ),
    "view_image": ToolDefinition("view_image", ViewImageArgs, True, _view_image, "View an image on demand: a project file or a thread attachment, returned to the model as a vision part.", tier="default"),
    "artifact.save": ToolDefinition(
        "artifact.save", ArtifactSaveArgs, False, _save_artifact,
        "Save a downloadable file artifact for the current conversation.", tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Adds a downloadable file inside this conversation's own thread.",
    ),
    "artifact.pdf": ToolDefinition(
        "artifact.pdf", ArtifactPdfArgs, False, _artifact_pdf,
        "Render a professional PDF report from a structured spec (not HTML) and publish it to the project's outputs folder.",
        tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Renders a report into this conversation's own thread.",
    ),
    "artifact.update": ToolDefinition(
        "artifact.update", ArtifactUpdateArgs, False, _update_artifact,
        "Rewrite an artifact you already saved in this conversation, as a new version. The previous version is kept. Pass the artifact_id returned by artifact.save or artifact.update; use artifact.save when you mean to create a different file.",
        tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Appends a new revision of an artifact this thread produced and keeps the previous one.",
    ),
    "artifact.delete": ToolDefinition(
        "artifact.delete", ArtifactDeleteArgs, False, _delete_artifact,
        "Delete an artifact you saved in this conversation, with every version it has. Pass the artifact_id returned by artifact.save or artifact.update.",
        tier="default",
        approval=ApprovalClass.LOW_RISK_WRITE, self_scoped=True,
        justification="Deletes only an artifact this conversation produced.",
    ),
    "project.create": ToolDefinition(
        "project.create", ProjectCreateArgs, False, _project_create,
        "Create a project namespace.", tier="opt_in",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Creates a namespace the rest of the fleet can address.",
    ),
    "project.rename": ToolDefinition(
        "project.rename", ProjectRenameArgs, False, _project_rename,
        "Rename a project.", tier="opt_in",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Changes the slug other operators and stored links address.",
    ),
    "project.archive": ToolDefinition(
        "project.archive", ProjectArchiveArgs, False, _project_archive,
        "Archive a project.", tier="opt_in",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Makes a project read-only for every writer.",
    ),
    "project.merge": ToolDefinition(
        "project.merge", ProjectMergeArgs, False, _project_merge,
        "Merge projects.", tier="opt_in",
        approval=ApprovalClass.APPROVED_WRITE,
        justification="Tombstones one project and moves its files into another.",
    ),
}


# The three views below are derived from the definitions above, never written twice. Flipping one
# tool's class moves it between them in the same edit, and `approval_table()` is the export that a
# test pins.
APPROVED_WRITE_ALLOWLIST = frozenset(
    name for name, definition in TOOL_REGISTRY.items()
    if definition.approval is ApprovalClass.APPROVED_WRITE
)
# Self-scoped low-risk writes: the rows they reach are ones this assistant produced, and the
# authenticated thread is the scope. Memory capture reads this to tell those writes apart.
AUTONOMOUS_WRITE_ALLOWLIST = frozenset(
    name for name, definition in TOOL_REGISTRY.items()
    if definition.approval is ApprovalClass.LOW_RISK_WRITE and definition.self_scoped
)


def approval_table() -> dict[str, dict[str, str]]:
    """The tool -> approval table this registry declares, with the reason for each class."""
    return {
        name: {"class": definition.approval.value, "justification": definition.justification}
        for name, definition in TOOL_REGISTRY.items()
    }


def approval_required(name: str, *, thread_id: object = None) -> bool:
    """Whether `name` must pause for an approval in this turn.

    The definition's class is the only authority. A self-scoped low-risk write keeps its pause
    without an authenticated thread: there would be no scope to bound the write to, so the
    unsubstantiated case falls back to asking rather than to running.
    """
    definition = TOOL_REGISTRY.get(name)
    if definition is None:
        return False
    if definition.approval is ApprovalClass.APPROVED_WRITE:
        return True
    if definition.approval is ApprovalClass.LOW_RISK_WRITE and definition.self_scoped:
        return not (type(thread_id) is int and thread_id > 0)
    return False


ROLE_TOOL_ALLOWLIST: dict[str, frozenset[UserRole]] = {
    "assistant.capabilities": frozenset(UserRole),
    "customers.search": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.list": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.search": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.list": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.get": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.failed_messages": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.set_state": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.assign": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.reply": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.retry_message": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "appointments.upcoming": frozenset({UserRole.ADMIN, UserRole.OPERADOR, UserRole.TECNICO}),
    "customers.operational_history": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.create": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.update": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.set_state": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.archive": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.unarchive": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.merge_preview": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "customers.merge": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.list": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.get": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.create": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.update": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.archive": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.unarchive": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.ack": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases.start_evaluation": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "users.assignable": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "kb.retrieve": frozenset({UserRole.ADMIN, UserRole.OPERADOR, UserRole.TECNICO}),
    "kb.propose_document": frozenset({UserRole.ADMIN}),
    "chatbot.simulate": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "chatbot.eval_regression": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "list_project_files": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "read_project_file": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "project_file.save": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "project_file.update": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "view_image": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "artifact.save": frozenset(UserRole),
    "artifact.pdf": frozenset(UserRole),
    "artifact.update": frozenset(UserRole),
    "artifact.delete": frozenset(UserRole),
    "memory.read": frozenset(UserRole),
    "memory.search": frozenset(UserRole),
    "memory.write": frozenset(UserRole),
    "memory.update": frozenset(UserRole),
    "memory.delete": frozenset(UserRole),
    "dashboard.summary": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "analytics.chatbot_metrics": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "analytics.chatbot_conversations": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "conversations.transcript": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "settings.update": frozenset({UserRole.ADMIN}),
    "settings.read": frozenset({UserRole.ADMIN}),
    "settings.revert": frozenset({UserRole.ADMIN}),
    "web.search": frozenset(UserRole),
    "web.fetch": frozenset(UserRole),
    "automation.create_rule": frozenset({UserRole.ADMIN}),
    "project.list": frozenset(UserRole),
    "project.find": frozenset(UserRole),
    "project.create": frozenset(UserRole),
    "project.rename": frozenset(UserRole),
    "project.archive": frozenset(UserRole),
    "project.merge": frozenset(UserRole),
}

# Roles that may read business-shared memory (agent-role-access D2/D3/D5).
# `tecnico` is excluded here for the same reason its tool map denies every
# business read; both declarations are asserted together in tests.
BUSINESS_MEMORY_ROLES: frozenset[str] = frozenset({"admin", "operador"})


def is_tool_allowed_for_role(name: str, role: str) -> bool:
    """Whether `role` may execute `name`. Unknown or non-string roles fail closed."""
    if not isinstance(role, str):
        return False
    try:
        user_role = UserRole(role)
    except ValueError:
        return False
    return user_role in ROLE_TOOL_ALLOWLIST.get(name, frozenset())


def get_tool(name: str) -> ToolDefinition:
    try:
        return TOOL_REGISTRY[name]
    except KeyError as exc:
        raise ToolValidationError(f"unknown assistant tool: {name}") from exc


def tool_schemas() -> dict[str, dict]:
    return {name: definition.schema() for name, definition in TOOL_REGISTRY.items()}


def _handler_savepoint(session):
    """Isolate one tool handler so its failure cannot poison the request transaction."""
    begin_nested = getattr(session, "begin_nested", None)
    return begin_nested() if callable(begin_nested) else nullcontext()


def _tool_error_result(name: str, definition: ToolDefinition, reason: str) -> dict:
    return {
        "tool": name,
        "status": "error",
        "read_only": definition.read_only,
        "error": reason,
        "evidence": {"tool": name, "status": "error", "reason": reason},
    }


def _recorded_retry_message_replay(
    session, name, arguments, approval, *, actor, role, trusted_thread_id, proyecto
):
    """Return the outcome recorded for an exact consumed retry operation, if any.

    Replaying an already-recorded `conversations.retry_message` returns the projection that
    operation recorded (`message.retry_outcome`), not a live-row recomputation, with no provider
    call, audit or attempt increment, even when a later retry changed the message. Approval
    exactness, identity/scope and the recorded audits must match; otherwise the caller falls
    through to the normal validation path.
    """
    if name != "conversations.retry_message" or not isinstance(approval, dict):
        return None
    if not _provider_session_available(session):
        return None
    approved_context = approval.get("execution_context")
    if not isinstance(approved_context, dict):
        return None
    if actor is None or not getattr(actor, "active", False):
        return None
    if approved_context.get("actor") != actor_binding(actor, role):
        return None
    if (approved_context.get("scope") or {}) != {
        "thread_id": trusted_thread_id,
        "proyecto": proyecto,
    }:
        return None
    if not validate_execution({"tool": name, "arguments": arguments}, approval):
        return None
    operation_id = approval_operation_id(approval)
    if not operation_id:
        return None
    from sqlalchemy import select
    from app.models import AuditLog, Message, MessageDirection

    conversation_id = arguments.get("conversation_id")
    message_id = arguments.get("message_id")
    audits = session.scalars(
        select(AuditLog).where(
            AuditLog.entity_id == str(message_id),
            AuditLog.action == "message.retry_requested",
        )
    ).all()
    actor_username = getattr(actor, "username", None)
    if not any(
        (entry.after or {}).get("request_id") == operation_id
        and (entry.after or {}).get("conversation_id") == conversation_id
        and (actor_username is None or entry.actor == actor_username)
        for entry in audits
    ):
        return None
    from app.services import conversations

    has_outcome, recorded = conversations.recorded_retry_outcome(
        session,
        message_id,
        operation_id,
        conversation_id=conversation_id,
        actor=actor_username,
    )
    if not has_outcome or recorded is None:
        raise ToolValidationError(RETRY_OUTCOME_MISSING_ERROR)
    message = session.scalar(
        select(Message)
        .where(Message.id == message_id)
        .execution_options(populate_existing=True)
    )
    if (
        message is None
        or message.conversation_id != conversation_id
        or message.direction != MessageDirection.OUTBOUND
    ):
        return None
    return {
        "tool": name,
        "status": "completed",
        "read_only": False,
        "result": _plain({
            field: recorded[field] for field in conversations.MESSAGE_WRITE_FIELDS
        }),
    }


_T3_PRECONDITION_TOOLS = frozenset({
    "project.create", "project.rename", "project.archive", "project.merge",
    "automation.create_rule",
})


def _require_exact_execution(name, payload, approval, current_context):
    if validate_execution(payload, approval, current_context=current_context):
        return
    if (
        name in _T3_PRECONDITION_TOOLS
        and isinstance(approval, dict)
        and validate_execution(payload, approval)
        and isinstance(current_context, dict)
    ):
        current = {
            "tool": payload.get("tool"),
            "arguments": payload.get("arguments"),
            "actor": current_context.get("actor"),
            "scope": current_context.get("scope") or {},
            "preconditions": current_context.get("preconditions") or {},
            "effects": current_context.get("effects") or {},
            "recipient": current_context.get("recipient"),
        }
        if execution_context_mismatch(
            approval.get("execution_context") or {}, current
        ) == "preconditions are no longer satisfied":
            raise ToolValidationError("preconditions are no longer satisfied")
    raise ToolValidationError("approval does not match exact tool arguments")


def execute_tool(
    session,
    name: str,
    arguments: dict,
    *,
    approval: dict | None = None,
    task_binding: dict | None = None,
    whitelist: set[str] | frozenset[str] | None = None,
    role: str | None = None,
    cost_allowed: bool = True,
    trusted_thread_id: int | None = None,
    proyecto: str = "default",
    owner_id: int | None = None,
    project_id: int | None = None,
) -> dict:
    """Execute one allow-listed tool using the authenticated chat-thread owner."""
    definition = get_tool(name)
    if whitelist is not None and name not in whitelist:
        raise ToolValidationError(f"tool is not whitelisted: {name}")
    if not isinstance(role, str) or role not in {item.value for item in UserRole}:
        raise ToolValidationError("unrecognized actor role")
    if not is_tool_allowed_for_role(name, role):
        raise ToolValidationError(f"tool is not authorized for role {role}: {name}")
    approval_class = definition.approval
    # Owner-scoped tools must never fall back to the null-owner business namespace.
    # Project tools carry no thread signal, so they always require the authenticated
    # owner (R3-001). Memory tools are owner-scoped inside an authenticated thread;
    # own-scope read/search already fail closed on a missing thread in their handler.
    owner_scoped = name.startswith("project.") or name in {"list_project_files", "read_project_file", "project_file.save", "project_file.update", "view_image", "artifact.save", "artifact.pdf", "artifact.update", "artifact.delete"} or (
        name.startswith("memory.") and type(trusted_thread_id) is int and trusted_thread_id > 0
    )
    if owner_scoped and owner_id is None:
        raise ToolValidationError("owner-scoped tool requires the authenticated owner")
    # A self-scoped low-risk write reaches only rows this assistant produced, and the thread is
    # what scopes them: without a positive thread id there is nothing to bound it to, so the
    # dispatch is refused instead of being widened to the project.
    if approval_class is ApprovalClass.LOW_RISK_WRITE and definition.self_scoped and (
        type(trusted_thread_id) is not int or trusted_thread_id <= 0
    ):
        raise ToolValidationError("autonomous memory write requires a positive trusted thread id")
    if not cost_allowed:
        raise ToolValidationError("assistant cost limit blocks tool execution")
    try:
        parsed = definition.args_model.model_validate(arguments)
    except Exception as exc:
        raise ToolValidationError(f"invalid arguments for {name}") from exc
    actor = None
    has_transaction_api = callable(getattr(session, "in_transaction", None))
    had_transaction = has_transaction_api and session.in_transaction()
    if owner_id is not None and callable(getattr(session, "get", None)):
        actor = session.get(User, owner_id)
        if actor is None:
            # A user-owned execution must never fall back to actor=None when the
            # actor row is missing (deleted after the run started). Internal
            # contexts are represented by owner_id=None, not by a missing row.
            raise ActorAuthorizationRevoked("actor is not authorized")
    # F3 U6 / D-2: authorization is revalidated fresh at the point of effect, not just
    # at run start. The actor row is NOT locked here: the documented global lock order
    # is Customer -> Case -> User -> Appointment (R4-001), so locking User before a
    # handler that locks a case/conversation would deadlock with assignment paths.
    if actor is not None:
        actor = revalidate_actor_authorization(
            session,
            actor,
            expected_role=role if not definition.read_only else None,
            for_update=not definition.read_only,
        )
        if definition.read_only:
            current_role = getattr(getattr(actor, "role", None), "value", getattr(actor, "role", None))
            if isinstance(current_role, str) and not is_tool_allowed_for_role(name, current_role):
                raise ActorAuthorizationRevoked("actor is not authorized")
    parsed_arguments = parsed.model_dump()
    replay = _recorded_retry_message_replay(
        session,
        name,
        parsed_arguments,
        approval,
        actor=actor,
        role=role,
        trusted_thread_id=trusted_thread_id,
        proyecto=proyecto,
    )
    if replay is not None:
        return replay
    try:
        current_inputs = execution_context_inputs(
            session,
            name,
            parsed_arguments,
            actor=actor,
            actor_role=role,
            scope={"thread_id": trusted_thread_id, "proyecto": proyecto},
        )
    except ToolValidationError as exc:
        if (
            (
                name in {"cases.create", "customers.merge"}
                or (
                    name == "cases.update"
                    and "unarchive it explicitly" in str(exc)
                )
            )
            and isinstance(approval, dict)
            and isinstance(approval.get("execution_context"), dict)
        ):
            raise ToolValidationError("preconditions are no longer satisfied") from None
        raise
    if definition.external_io and has_transaction_api and not had_transaction:
        # The turn transaction was already released before this external-I/O wait. The actor and
        # context lookups must not pin a pooled connection for the whole wait: detach the actor
        # so it stays readable, then end the short lookup transaction before the handler runs.
        if actor is not None and callable(getattr(session, "expunge", None)):
            session.expunge(actor)
        release_transaction(session)
    current_context = {**current_inputs, "tool": name, "arguments": parsed_arguments}
    payload = {"tool": name, "arguments": parsed_arguments}
    if task_binding is not None:
        payload["task_binding"] = task_binding
    project_approval = None
    if name.startswith("project.") and approval:
        project_payload = (
            task_binding.get("project_payload")
            if isinstance(task_binding, dict) and isinstance(task_binding.get("project_payload"), dict)
            else approval.get("project_payload")
        )
        if isinstance(project_payload, dict):
            payload["project_payload"] = project_payload
        _require_exact_execution(name, payload, approval, current_context)
        decision = project_payload.get("decision") if isinstance(project_payload, dict) else None
        if name == "project.create" and (
            not isinstance(project_payload, dict)
            or set(project_payload) != {"operation", "arguments", "decision"}
            or project_payload.get("operation") != "create"
            or project_payload.get("arguments") != parsed.model_dump()
            or not isinstance(decision, dict)
            or set(decision) not in ({"selected_slug"}, {"create_distinct"}, {"create_anyway"})
            or ("selected_slug" in decision and not isinstance(decision["selected_slug"], str))
            or ("create_distinct" in decision and decision["create_distinct"] is not True)
            or ("create_anyway" in decision and decision["create_anyway"] is not True)
        ):
            raise ToolValidationError("project create approval is missing an explicit decision")
        if name == "project.find" and set(decision or {}) != {"selected_slug"}:
            # `find` only reads the namespace the owner selected: any other decision means the
            # approval never answered the question it asked.
            raise ToolValidationError("project approval is missing an explicit decision")
        if name in {"project.find", "project.create"}:
            project_approval = projects._ApprovedProjectDecision(
                operation=name.removeprefix("project."), decision=decision
            )
    if approval_class is ApprovalClass.APPROVED_WRITE and not approval:
        raise ToolValidationError("write tool requires consumed exact approval")
    if approval_class is ApprovalClass.APPROVED_WRITE and not project_approval:
        _require_exact_execution(name, payload, approval or {}, current_context)
    operation_id = approval_operation_id(approval) if approval else None
    approved_context = (approval or {}).get("execution_context") if isinstance(approval, dict) else None
    if not isinstance(approved_context, dict):
        approved_context = current_context
    dispatch_context = {
        "actor": actor,
        "owner_id": owner_id,
        "role": role,
        "whitelist": whitelist,
        "trusted_thread_id": trusted_thread_id,
        "proyecto": proyecto,
        "project_id": project_id,
        "operation_id": operation_id,
        "request_id": operation_id,
        "execution_context": approved_context,
        "_approval": project_approval,
    }
    handler_parameters = inspect.signature(definition.handler).parameters
    handler_kwargs = {
        key: value
        for key, value in dispatch_context.items()
        if key in handler_parameters
    }
    try:
        with _handler_savepoint(session):
            result = _plain(definition.handler(session, parsed, **handler_kwargs))
    except SearchFailure as exc:
        return _tool_error_result(name, definition, str(exc))
    except ToolValidationError:
        raise
    except projects.ProjectSlugConflictError as exc:
        return _tool_error_result(name, definition, str(exc))
    except SQLAlchemyError as exc:
        logger.warning("assistant tool %s failed with a database error: %s", name, type(exc).__name__)
        return _tool_error_result(name, definition, "database operation failed; no changes were applied")
    except Exception as exc:
        return _tool_error_result(name, definition, str(exc))
    if isinstance(result, dict) and result.get("requires_approval"):
        plan = {"tool": name, "arguments": parsed_arguments}
        return {
            "tool": name,
            "status": "approval_pending",
            "read_only": definition.read_only,
            "result": result,
            # The candidates the handler just found are the only ones the owner may choose from, so
            # they travel with the approval instead of being re-derived from the client's request.
            "approval": issue_approval(
                plan, candidates=result.get("candidates"), context=current_inputs
            ),
        }
    return {"tool": name, "status": "completed", "read_only": definition.read_only, "result": result}


EXECUTION_CONTEXT_PROVIDERS.update({
    "conversations.set_state": _conversations_set_state_context,
    "conversations.assign": _conversations_assign_context,
    "conversations.reply": _conversations_reply_context,
    "conversations.retry_message": _conversations_retry_message_context,
    "cases.create": _cases_create_context,
    "cases.update": _cases_update_context,
    "cases.archive": _cases_archive_context,
    "cases.unarchive": _cases_unarchive_context,
    "cases.ack": _cases_ack_context,
    "cases.start_evaluation": _cases_start_evaluation_context,
    "customers.create": _customers_create_context,
    "customers.update": _customers_update_context,
    "customers.set_state": _customers_set_state_context,
    "customers.archive": _customers_archive_context,
    "customers.unarchive": _customers_unarchive_context,
    "customers.merge": _customers_merge_context,
    "kb.propose_document": _kb_propose_document_context,
    "settings.update": _settings_update_context,
    "settings.revert": _settings_revert_context,
    "project.create": _project_create_context,
    "project.rename": _project_rename_context,
    "project.archive": _project_archive_context,
    "project.merge": _project_merge_context,
    "automation.create_rule": _automation_create_rule_context,
})
