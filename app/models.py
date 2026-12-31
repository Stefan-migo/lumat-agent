"""ORM models mapping the migrated schema (design Data Model, 10 tables).

The schema is created by `db/migrations/001_init.sql` — SQLAlchemy maps to the
existing tables and never runs `create_all`. Enums mirror the PG enum types
created by the migration (labels must match exactly).
"""

import enum
from datetime import date, datetime, time

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    SmallInteger,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, REAL
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# Embedding dimensionality, local fastembed (db/migrations/008_local_embeddings.sql
# resized the column from 1536 to 384; keep in sync with kb.EMBED_DIMS).
EMBED_DIMS = 384


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def pg_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """PG-native Enum that stores the *member values* (labels in 001_init.sql).

    SQLAlchemy's default `Enum` persists member NAMES ("NUEVO") unless told
    otherwise; the migration creates the enum with lowercase labels, so we map
    values explicitly.
    """
    return Enum(
        enum_cls,
        name=name,
        create_type=False,
        values_callable=lambda members: [m.value for m in members],
    )


# ---------------------------------------------------------------------------
# Enums (labels must match db/migrations/001_init.sql CREATE TYPE)
# ---------------------------------------------------------------------------

class CustomerState(str, enum.Enum):
    NUEVO = "nuevo"
    CONTACTADO = "contactado"
    PENDIENTE = "pendiente"
    AGENDADO = "agendado"
    EN_EVALUACION = "en_evaluacion"
    FINALIZADO = "finalizado"
    CANCELADO = "cancelado"
    POSTVENTA = "postventa"


class UserRole(str, enum.Enum):
    ADMIN = "admin"
    OPERADOR = "operador"
    TECNICO = "tecnico"


class ConversationState(str, enum.Enum):
    BOT = "bot"
    HUMAN = "human"
    CLOSED = "closed"


class MessageDirection(str, enum.Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class MessageType(str, enum.Enum):
    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    DOCUMENT = "document"
    STICKER = "sticker"
    LOCATION = "location"
    CONTACTS = "contacts"
    OTHER = "other"


class MessageStatus(str, enum.Enum):
    RECEIVED = "received"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class DeliveryStatus(str, enum.Enum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    UNKNOWN = "unknown"


class DocumentFormat(str, enum.Enum):
    PDF = "pdf"
    MD = "md"
    CSV = "csv"
    DOCX = "docx"
    XLSX = "xlsx"


class KbVisibility(str, enum.Enum):
    CUSTOMER = "customer"
    INTERNAL = "internal"


class MemoryType(str, enum.Enum):
    DECISION = "decision"
    DISCOVERY = "discovery"
    PATTERN = "pattern"
    PREFERENCE = "preference"
    CUSTOMER_MEMO = "customer_memo"
    SUMMARY = "summary"
    SESSION = "session"
    PROMPT = "prompt"


class MemoryStatus(str, enum.Enum):
    ACTIVE = "active"
    NEEDS_REVIEW = "needs_review"
    ARCHIVED = "archived"


class MemoryProducer(str, enum.Enum):
    USER = "user"
    SYSTEM = "system"
    AGENT = "agent"
    PIPELINE = "pipeline"


class MemoryVisibility(str, enum.Enum):
    THREAD = "thread"
    GLOBAL = "global"


class AppointmentStatus(str, enum.Enum):
    BOOKED = "booked"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


class TechnicianVisitState(str, enum.Enum):
    """Where the technician is relative to the visit (S5).

    An axis orthogonal to `AppointmentStatus`: it is never folded into that enum.
    Forward-only, and only the two field quick-action states are storable."""

    EN_ROUTE = "en_route"
    ARRIVED = "arrived"


class ObservationType(str, enum.Enum):
    RECURRENCIA = "recurrencia"
    SIN_RESPUESTA = "sin_respuesta"
    RIESGO = "riesgo"
    OPORTUNIDAD = "oportunidad"


class ProjectStatus(str, enum.Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        Index(
            "uq_projects_owner_normalized_slug",
            "owner_id",
            text("lower(btrim(slug))"),
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[ProjectStatus] = mapped_column(
        String(20),
        default=ProjectStatus.ACTIVE,
        server_default="active",
        nullable=False,
    )
    purpose_embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIMS), nullable=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProjectAlias(Base):
    __tablename__ = "project_aliases"
    __table_args__ = (
        UniqueConstraint("owner_id", "alias", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("projects.id"), nullable=False)
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    alias: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = _ts()


class ProjectAudit(Base):
    __tablename__ = "project_audit"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("projects.id"))
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts()

class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    phone_e164: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(200))
    comuna: Mapped[str | None] = mapped_column(String(100))
    address: Mapped[str | None] = mapped_column(Text)
    # 068: the address is checked against the official street master before it
    # is trusted. `direccion_estado` records how far that check got (a street
    # found with its number inside an official range is not the same fact as a
    # commune the master does not cover), `direccion_fuente` records who
    # provided the truth, and the coordinates stay nullable until a location
    # pin supplies them. Written by `app/services/address_validation.py`.
    direccion_estado: Mapped[str | None] = mapped_column(String(20))
    direccion_fuente: Mapped[str | None] = mapped_column(String(20))
    direccion_lat: Mapped[float | None] = mapped_column(
        Double, nullable=True
    )
    direccion_lon: Mapped[float | None] = mapped_column(
        Double, nullable=True
    )
    direccion_validada_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 065: D7 — does this person decide the spending for the work? Three states,
    # default `si` (no evidence to the contrary). `duda` means "there is a hint
    # that someone else decides, not a proof" and is what makes the bot ask the
    # single question when money is on the table; `no` means the conversation
    # proved it. Written by `app/services/case_ficha.py` from the customer's own
    # words, never guessed from the intent.
    decide_spending: Mapped[str] = mapped_column(
        String(10), default="si", server_default="si"
    )
    state: Mapped[CustomerState] = mapped_column(
        pg_enum(CustomerState, "customer_state"),
        default=CustomerState.NUEVO,
        server_default="nuevo",
    )
    consent_status: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    merged_into_customer_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("customers.id")
    )
    created_at: Mapped[datetime] = _ts()


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        pg_enum(UserRole, "user_role"),
        default=UserRole.OPERADOR,
        server_default="operador",
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # 077 (lumat-mcp S10): an admin toggles MCP eligibility per user; off by default and
    # never a role-derived shortcut. `admin`/`operador` still need this flag; `tecnico`
    # never becomes eligible. The gate itself lives in app/services/mcp_connections.py.
    mcp_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # 089 (F2 S5): explicit backup owner capability, independent of role. At most one
    # row can be true (partial unique index in 089); provisioned only by CLI, never by
    # an API body, and protected from mutations by other admins in the panel API.
    backup_owner: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email: Mapped[str | None] = mapped_column(String(200))
    name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(30))
    position: Mapped[str | None] = mapped_column(String(120))


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("idx_conversations_customer_id", "customer_id"),
        Index("idx_conversations_responsible_id", "responsible_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("customers.id"), nullable=False
    )
    wa_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    state: Mapped[ConversationState] = mapped_column(
        pg_enum(ConversationState, "conversation_state"),
        default=ConversationState.BOT,
        server_default="bot",
    )
    responsible_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    summary: Mapped[str | None] = mapped_column(Text)
    captured_data: Mapped[dict | None] = mapped_column(JSONB)  # 003: CM-2 capture state
    # 086 (F6b/S4): the latest closed conversation this new thread continues;
    # written only when the new row is created, never back to the closed row.
    previous_conversation_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("conversations.id")
    )
    # 064 / chat-rafagas S3: turns the bot has answered in this conversation. A
    # turn is one burst of customer messages, not one message, so a first contact
    # that arrives as "Hola" + "¿Cómo estás?" is still turn 1.
    turn_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    created_at: Mapped[datetime] = _ts()
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("transcript_attempts >= 0", name="messages_transcript_attempts_check"),
        Index("idx_messages_conversation_id", "conversation_id"),
        Index(
            "idx_messages_audio_transcript_pending",
            "created_at",
            postgresql_where=text("msg_type = 'audio' AND direction = 'inbound' AND transcript IS NULL"),
        ),
        # mirrors the partial unique index from the migration (WH-5)
        Index(
            "uq_messages_wamid_inbound",
            "wamid",
            unique=True,
            postgresql_where="direction = 'inbound' AND wamid IS NOT NULL",
        ),
        Index(
            "uq_messages_outbound_request_id",
            "request_id",
            unique=True,
            postgresql_where="direction = 'outbound' AND request_id IS NOT NULL",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    wamid: Mapped[str | None] = mapped_column(String(255))
    author_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    request_id: Mapped[str | None] = mapped_column(String(255))
    recipient_phone: Mapped[str | None] = mapped_column(String(20))
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("conversations.id"), nullable=False
    )
    direction: Mapped[MessageDirection] = mapped_column(
        pg_enum(MessageDirection, "message_direction"),
        nullable=False,
    )
    msg_type: Mapped[MessageType] = mapped_column(
        pg_enum(MessageType, "message_type"),
        default=MessageType.TEXT,
        server_default="text",
    )
    text: Mapped[str | None] = mapped_column(Text)
    media_url: Mapped[str | None] = mapped_column(Text)
    meta_media_id: Mapped[str | None] = mapped_column(String(255))
    stored_path: Mapped[str | None] = mapped_column(Text)
    content_type: Mapped[str | None] = mapped_column(String(255))
    filename: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    caption: Mapped[str | None] = mapped_column(Text)
    transcript: Mapped[str | None] = mapped_column(Text)
    transcript_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transcript_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    media_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    status: Mapped[MessageStatus] = mapped_column(
        pg_enum(MessageStatus, "message_status"),
        default=MessageStatus.RECEIVED,
        server_default="received",
    )
    delivery_status: Mapped[DeliveryStatus | None] = mapped_column(
        pg_enum(DeliveryStatus, "delivery_status")
    )
    delivery_error: Mapped[str | None] = mapped_column(Text)
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict | None] = mapped_column(JSONB)
    cost_llm: Mapped[float | None] = mapped_column(Numeric(12, 6))
    cost_meta: Mapped[float | None] = mapped_column(Numeric(12, 6))
    # 091: first verifiable receipt instant at Lumat's ingress boundary (F1-E1).
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()


class Commitment(Base):
    """A verbatim promise made in a conversation, with only declared due dates."""

    __tablename__ = "commitments"
    __table_args__ = (
        Index("idx_commitments_conversation_id", "conversation_id"),
        Index("idx_commitments_customer_id", "customer_id"),
        Index("idx_commitments_status_due_at", "status", "due_at"),
        Index("uq_commitments_source_message_id", "source_message_id", unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("conversations.id"), nullable=True
    )
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("customers.id"), nullable=False
    )
    source_message_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("messages.id"), nullable=True
    )
    promise_text: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(String(20), nullable=False)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pendiente", server_default="pendiente"
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        Index("idx_cases_conversation_id", "conversation_id"),
        Index("idx_cases_customer_id", "customer_id"),
        Index("idx_cases_origin_case_id", "origin_case_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("conversations.id"), nullable=True
    )
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("customers.id"), nullable=False
    )
    # 065: D5 — the case this one comes from. A post-service visit DECLARES the
    # work it follows (Antonieta the day after the maintenance, Marcelo Aceituno
    # with a year-long warranty) instead of existing as an unrelated row. Null
    # for a first case; the prior case is never reopened or rewritten.
    origin_case_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("cases.id"))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # 007: created_at (panel ordering + KPI windows, T5.3/T5.5).
    created_at: Mapped[datetime] = _ts()
    service: Mapped[str | None] = mapped_column(String(100))
    amount: Mapped[float | None] = mapped_column(Numeric)
    priority: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str | None] = mapped_column(String(50))
    emergency: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    responsible_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    summary: Mapped[str | None] = mapped_column(Text)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evaluation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evaluation_started_by: Mapped[str | None] = mapped_column(String(100))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 005: EM-4 notification state (T4.3) — notified_at set when the owner/
    # technician notification was delivered on ANY channel (whatsapp/email);
    # the reminder sweep keys off it. acknowledged_at/ack_by record the ack.
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_by: Mapped[str | None] = mapped_column(String(100))
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 006: HH-2 deriva bundle snapshot (history + summary + customer +
    # captured fields), built by the handoff node at escalation time.
    bundle: Mapped[dict | None] = mapped_column(JSONB)


class CustomerNote(Base):
    """Internal staff note on a customer ficha (CR-4; 002_customer_notes.sql).

    Staff-only (admin/operador) — never exposed to the customer. The schema
    keeps notes out of the `customers` row on purpose (CR-4: visible to staff
    only); the panel renders them from this table.
    """

    __tablename__ = "customer_notes"
    __table_args__ = (
        Index("idx_customer_notes_customer_id", "customer_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("customers.id"), nullable=False
    )
    note: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = _ts()


class CustomerEquipment(Base):
    """Customer equipment ficha; migration 035, with verbatim D5 capture details."""

    __tablename__ = "customer_equipment"
    __table_args__ = (
        Index("idx_customer_equipment_customer_id", "customer_id"),
        # Conversation uniqueness moved to migration 072: one unlinked pending mention per
        # conversation and equipment type, so a confirmed row cannot block a fresh mention.
        Index("idx_customer_equipment_source_conversation", "source_conversation_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("customers.id"), nullable=False
    )
    equipment_type: Mapped[str | None] = mapped_column(String(50))
    brand: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(100))
    age: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[str | None] = mapped_column(Text)
    source_conversation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("conversations.id")
    )
    # No server default: legacy rows are backfilled explicitly by migration 072. The ORM
    # default keeps a forgotten insert from claiming a human verified it — it becomes a
    # pending mention instead, which an operator still has to confirm.
    identification_status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    merged_into_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("customer_equipment.id")
    )
    merged_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ConversationEvent(Base):
    __tablename__ = "conversation_events"
    __table_args__ = (
        Index("idx_conversation_events_conversation_id", "conversation_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("conversations.id"), nullable=False
    )
    event: Mapped[str] = mapped_column(String(100), nullable=False)
    cause: Mapped[str | None] = mapped_column(Text)
    # 006: HH-1 transition actor (system | bot | rule); NULL for pre-006 rows.
    actor: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _ts()


class KbDocument(Base):
    __tablename__ = "kb_documents"
    __table_args__ = (Index("idx_kb_documents_project_id", "project_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("projects.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    format: Mapped[DocumentFormat] = mapped_column(
        pg_enum(DocumentFormat, "document_format"),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    active_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # 027: KB audience. `internal` is the fail-safe default: a document nobody
    # classified stays out of the customer-facing chatbot's reach.
    visibility: Mapped[KbVisibility] = mapped_column(
        pg_enum(KbVisibility, "kb_visibility"),
        nullable=False,
        default=KbVisibility.INTERNAL,
        server_default="'internal'",
    )
    provider: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(100))
    cost_meta: Mapped[float | None] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class KbChunk(Base):
    __tablename__ = "kb_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "version", "chunk_index"),
        Index("idx_kb_chunks_document_id", "document_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("kb_documents.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source_meta: Mapped[dict | None] = mapped_column(JSONB)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIMS), nullable=False)


class Memory(Base):
    """Persistent, domain-aware memory row (099_memory.sql, MEM-1).

    Typed memories keyed by (proyecto, scope, entity_id, topic_key) with a 384d
    local embedding for hybrid vector+FTS recall (MEM-3). Only proyecto='default'
    is writable (MEM-2, enforced in app/services/memory.py).
    """

    __tablename__ = "memories"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "proyecto", "scope", "entity_id", "topic_key",
            name="uq_memories_owner_project_scope_entity_topic",
            postgresql_nulls_not_distinct=True,
        ),
        Index("idx_memories_entity", "scope", "entity_id"),
        Index(
            "uq_memories_normalized_content",
            "owner_id",
            "proyecto",
            "scope",
            "entity_id",
            "normalized_hash",
            unique=True,
            postgresql_where=text("normalized_hash IS NOT NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    proyecto: Mapped[str] = mapped_column(String(100), default="default", server_default="default")
    scope: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    tipo: Mapped[MemoryType] = mapped_column(
        pg_enum(MemoryType, "memory_type"),
        default=MemoryType.DECISION,
        server_default="decision",
    )
    titulo: Mapped[str] = mapped_column(String(255), nullable=False)
    contenido: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIMS), nullable=False)
    topic_key: Mapped[str] = mapped_column(String(255), default="general", server_default="general")
    normalized_hash: Mapped[str | None] = mapped_column(String(64))
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    pin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    handoff: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    review_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[MemoryStatus] = mapped_column(
        pg_enum(MemoryStatus, "memory_status"),
        default=MemoryStatus.ACTIVE,
        server_default="active",
    )
    producer: Mapped[MemoryProducer] = mapped_column(
        pg_enum(MemoryProducer, "memory_producer"),
        default=MemoryProducer.SYSTEM,
        server_default="system",
        nullable=False,
    )
    origin_thread_id: Mapped[str | None] = mapped_column(String(100))
    visibility: Mapped[MemoryVisibility] = mapped_column(
        pg_enum(MemoryVisibility, "memory_visibility"),
        default=MemoryVisibility.THREAD,
        server_default="thread",
        nullable=False,
    )
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MemoryRelation(Base):
    """A judged or human-resolved relation between two memory rows."""

    __tablename__ = "memory_relations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    id_a: Mapped[int] = mapped_column(BigInteger, ForeignKey("memories.id"), nullable=False)
    id_b: Mapped[int] = mapped_column(BigInteger, ForeignKey("memories.id"), nullable=False)
    relation: Mapped[str] = mapped_column(String(50), nullable=False)
    confidence: Mapped[float] = mapped_column(REAL, default=1.0, server_default="1.0")
    reason: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(20), default="judge", server_default="judge")
    human_resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()


class MemoryObservation(Base):
    """Typed observation linked to a memory (MEM-5; 099_memory.sql)."""

    __tablename__ = "memory_observations"
    __table_args__ = (
        Index("idx_memory_observations_entity", "scope", "entity_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    memory_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("memories.id"))
    scope: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    tipo: Mapped[ObservationType] = mapped_column(
        pg_enum(ObservationType, "observation_type"),
        nullable=False,
    )
    detalle: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = _ts()


class Settings(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PanelSecret(Base):
    __tablename__ = "panel_secrets"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PanelSession(Base):
    __tablename__ = "panel_sessions"
    __table_args__ = (
        Index(
            "idx_panel_sessions_active_user",
            "user_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    user_agent: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_hash: Mapped[str | None] = mapped_column(Text)


class McpConnection(Base):
    """One OAuth connection of a user to an MCP client (lumat-mcp S7, S10, S14, S18).

    Data only: no role, whitelist, tool ceiling or cost flag lives here. Permissions are
    resolved per call from current server state (S7). `project_id` is nullable because
    `default` is the legacy business namespace without a project row, and its FK cascades
    on delete so a deleted project removes the connection instead of orphaning it. The
    partial unique index keeps one live connection per (user, client).
    """

    __tablename__ = "mcp_connections"
    __table_args__ = (
        Index(
            "uq_mcp_connections_live_identity",
            "user_id",
            "client_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    client_id: Mapped[str] = mapped_column(Text, nullable=False)
    client_name: Mapped[str | None] = mapped_column(Text)
    project_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("projects.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class McpCredential(Base):
    """A hashed access or refresh credential of an MCP connection.

    Never stores the token itself. A rotated credential keeps its row with `revoked_at`
    and `replaced_by_hash`, exactly like `PanelSession`, so presenting it again is reuse
    rather than an unknown token (S14).
    """

    __tablename__ = "mcp_credentials"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('access', 'refresh')", name="ck_mcp_credentials_kind"
        ),
        Index("idx_mcp_credentials_connection", "connection_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    connection_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("mcp_connections.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_hash: Mapped[str | None] = mapped_column(Text)


class McpAuthorizationCode(Base):
    """A single-use, short-lived OAuth authorization code (lumat-mcp S9, S14).

    The digest is stored, never the code, and every binding the token exchange must verify
    lives on the row: client, exact redirect URI, consenting user, the PKCE (S256) challenge,
    and the RFC 8707 resource that becomes the token's `aud`. `consumed_at` is what makes the
    code single-use across processes; `expires_at` is minutes out. No role, whitelist or tool
    ceiling is stored (S7, S12): permissions resolve per call from current server state.
    """

    __tablename__ = "mcp_authorization_codes"
    __table_args__ = (
        CheckConstraint(
            "code_challenge_method = 'S256'",
            name="ck_mcp_authorization_codes_method",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    client_id: Mapped[str] = mapped_column(Text, nullable=False)
    redirect_uri: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    code_challenge: Mapped[str] = mapped_column(Text, nullable=False)
    code_challenge_method: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="S256"
    )
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class McpClient(Base):
    """An OAuth client registered dynamically with Lumat as authorization server (S23).

    Identity only, never a credential: the client is public, so there is no secret column and
    `token_endpoint_auth_method` is `none` for every row. `redirect_uris` holds the exact
    strings a request must match — no normalization, no wildcard — and the host of every one of
    them was checked against `MCP_DCR_REDIRECT_HOSTS` before the row was written.

    `revoked_at` is the per-client switch: a revoked row resolves to nothing, so the client can
    neither authorize nor exchange a code. `last_used_at` is nullable because "registered but
    never used" is a real state, and rendering it as the epoch is the mistake T13 fixed.
    """

    __tablename__ = "mcp_clients"
    __table_args__ = (Index("idx_mcp_clients_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    client_name: Mapped[str | None] = mapped_column(Text)
    redirect_uris: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class McpRateEvent(Base):
    """One counted request in the MCP surface's rolling quota window (lumat-mcp S20).

    The quota is data on purpose: a counter held in the process resets on restart and is
    not shared between workers, which is exactly what S20 forbids. The row carries the
    bucket key (a connection or an IP) and when it happened, nothing else — no tool name,
    no credential, no client identity.

    `connection_id` is nullable because the unauthenticated bucket is keyed by IP and has no
    connection. When it is present it exists to make the row die with the connection (a
    revoked and deleted connection leaves no quota history behind) and to let the test
    harness's `TRUNCATE users CASCADE` reach this table at all.
    """

    __tablename__ = "mcp_rate_events"
    __table_args__ = (
        Index("idx_mcp_rate_events_bucket", "bucket", "occurred_at"),
        Index("idx_mcp_rate_events_expiry", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bucket: Mapped[str] = mapped_column(Text, nullable=False)
    connection_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("mcp_connections.id", ondelete="CASCADE")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(100))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts()


class TechnicianAvailability(Base):
    __tablename__ = "technician_availability"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    technician_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class TechnicianWeeklySchedule(Base):
    __tablename__ = "technician_weekly_schedule"
    __table_args__ = (UniqueConstraint("technician_id", "weekday"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    technician_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    opens_at: Mapped[time] = mapped_column(Time, nullable=False)
    closes_at: Mapped[time] = mapped_column(Time, nullable=False)


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        Index("idx_appointments_customer", "customer_id", "starts_at"),
        Index("idx_appointments_case", "case_id", "starts_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    service: Mapped[str] = mapped_column(String(100), nullable=False)
    customer_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("customers.id"), nullable=False)
    case_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cases.id"), nullable=False)
    technician_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    local_start: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    timezone: Mapped[str] = mapped_column(String(100), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[AppointmentStatus] = mapped_column(
        pg_enum(AppointmentStatus, "appointment_status"),
        default=AppointmentStatus.BOOKED, server_default="booked",
    )
    technician_state: Mapped[TechnicianVisitState | None] = mapped_column(
        pg_enum(TechnicianVisitState, "technician_visit_state"), nullable=True
    )
    technician_state_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    history: Mapped[list["AppointmentHistory"]] = relationship(
        back_populates="appointment", order_by="AppointmentHistory.created_at, AppointmentHistory.id"
    )
    calendar_sync: Mapped["AppointmentCalendarSync | None"] = relationship(
        back_populates="appointment", uselist=False
    )


class AppointmentHistory(Base):
    __tablename__ = "appointment_history"
    __table_args__ = (Index("idx_appointment_history_appointment", "appointment_id", "created_at", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    appointment_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("appointments.id"), nullable=False)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    from_status: Mapped[AppointmentStatus | None] = mapped_column(pg_enum(AppointmentStatus, "appointment_status"))
    to_status: Mapped[AppointmentStatus] = mapped_column(pg_enum(AppointmentStatus, "appointment_status"), nullable=False)
    details: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts()
    appointment: Mapped[Appointment] = relationship(back_populates="history")


class AppointmentCalendarSync(Base):
    __tablename__ = "appointment_calendar_sync"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    appointment_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("appointments.id"), unique=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False, default="ics")
    uid: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    timezone: Mapped[str] = mapped_column(String(100), nullable=False)
    cancelled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    external_id: Mapped[str | None] = mapped_column(String(255))
    payload: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    appointment: Mapped[Appointment] = relationship(back_populates="calendar_sync")


class NotificationTemplateVersion(Base):
    __tablename__ = "notification_template_versions"
    __table_args__ = (UniqueConstraint("event", "channel", "locale", "version"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event: Mapped[str] = mapped_column(String(100), nullable=False)
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    locale: Mapped[str] = mapped_column(String(20), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    required_variables: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    approved: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    smtp_allowed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = _ts()


class DomainEvent(Base):
    """Durable transactional event consumed by the bounded H4 worker."""

    __tablename__ = "domain_events"
    __table_args__ = (
        UniqueConstraint("dedupe_key"),
        Index("idx_domain_events_claim", "status", "available_at", "leased_until", "id"),
        Index("idx_domain_events_entity", "entity_type", "entity_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    occurred_at: Mapped[datetime] = _ts()
    status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    available_at: Mapped[datetime] = _ts()
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str | None] = mapped_column(String(100))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)


class AutomationRule(Base):
    __tablename__ = "automation_rules"
    __table_args__ = (Index("idx_automation_rules_event", "event_type", "enabled"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    installation_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("automation_installations.id"), unique=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    conditions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    recipient_target: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default="customer", default="customer"
    )
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[str | None] = mapped_column(String(100))


class AutomationInstallation(Base):
    __tablename__ = "automation_installations"
    __table_args__ = (
        Index("uq_automation_installations_live_recipe", "recipe_id", unique=True, postgresql_where=text("removed_at IS NULL")),
        CheckConstraint(
            "send_modality IN ('single', 'simultaneous', 'fallback')",
            name="ck_automation_installations_send_modality",
        ),
        CheckConstraint(
            "primary_channel IS NULL OR primary_channel IN ('whatsapp', 'email')",
            name="ck_automation_installations_primary_channel",
        ),
        CheckConstraint(
            "(send_modality = 'fallback') = (primary_channel IS NOT NULL)",
            name="ck_automation_installations_modality_primary_channel",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    recipe_id: Mapped[str] = mapped_column(String(100), nullable=False)
    parameters: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_modality: Mapped[str] = mapped_column(
        String(20), nullable=False, default="single", server_default="single"
    )
    primary_channel: Mapped[str | None] = mapped_column(String(20))
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[str | None] = mapped_column(String(100))


class AutomationExecution(Base):
    __tablename__ = "automation_executions"
    __table_args__ = (
        UniqueConstraint("execution_key"),
        Index("idx_automation_executions_rule_time", "rule_id", "created_at"),
        Index("idx_automation_executions_event", "event_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("automation_rules.id"), nullable=False)
    event_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("domain_events.id"), nullable=False)
    execution_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    outcome: Mapped[str] = mapped_column(String(30), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    operation_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("notification_operations.id"))
    created_at: Mapped[datetime] = _ts()


class NotificationOperation(Base):
    __tablename__ = "notification_operations"
    __table_args__ = (Index("idx_notification_operations_due", "status", "next_attempt_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    recipient: Mapped[str] = mapped_column(String(255), nullable=False)
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source_entity: Mapped[str] = mapped_column(String(100), nullable=False)
    source_id: Mapped[str] = mapped_column(String(100), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("domain_events.id"))
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    next_attempt_at: Mapped[datetime] = _ts()
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    # 085: provider delivery axis mirrored from the attempt (F4 S2); it never
    # rewrites `status`, the operation's own state machine.
    provider_status: Mapped[str | None] = mapped_column(Text)
    provider_error: Mapped[str | None] = mapped_column(Text)
    provider_status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 091: frozen effective vigencia policy captured at the first claim (F1-E1).
    policy_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    attempts_log: Mapped[list["NotificationAttempt"]] = relationship(
        back_populates="operation", order_by="NotificationAttempt.id"
    )


class PanelNotification(Base):
    __tablename__ = "panel_notifications"
    __table_args__ = (UniqueConstraint("user_id", "operation_id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    operation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("notification_operations.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(100), nullable=False)
    event: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    operation: Mapped[NotificationOperation] = relationship()


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"
    __table_args__ = (UniqueConstraint("user_id", "event", name="uq_notification_preferences_user_event"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    event: Mapped[str] = mapped_column(String(80), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(Text, nullable=False)
    auth: Mapped[str] = mapped_column(Text, nullable=False)
    user_agent: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class InternalChatThread(Base):
    __tablename__ = "internal_chat_threads"
    __table_args__ = (Index("idx_internal_chat_threads_user_updated", "user_id", "updated_at", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    proyecto: Mapped[str] = mapped_column(String(100), default="default", server_default="default")
    title: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(30), default="open", server_default="open")
    assistant_state: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    current_plan: Mapped[dict | None] = mapped_column(JSONB)
    active_run_id: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class LlmUsageEvent(Base):
    """Report-oriented LLM measurement ledger (091_llm_usage_events.sql).

    Separate from the operational control columns (`messages.cost_llm`,
    `internal_chat_messages.cost_llm`); `cost_usd IS NULL` means the rate was
    unknown, while 0 is a real zero cost. Never stores prompts or content.
    """

    __tablename__ = "llm_usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    purpose: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Numeric(12, 6))
    rate_in_per_1m: Mapped[float | None] = mapped_column(Numeric(12, 6))
    rate_out_per_1m: Mapped[float | None] = mapped_column(Numeric(12, 6))
    rate_source: Mapped[str | None] = mapped_column(Text)
    rate_effective_date: Mapped[date | None] = mapped_column(Date)
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger)


class InternalChatMessage(Base):
    __tablename__ = "internal_chat_messages"
    __table_args__ = (Index("idx_internal_chat_messages_thread_created", "thread_id", "created_at", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    thread_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("internal_chat_threads.id", ondelete="CASCADE"), nullable=False)
    author: Mapped[str] = mapped_column(String(30), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="processing", server_default="processing")
    error: Mapped[str | None] = mapped_column(Text)
    assistant_metadata: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    cost_llm: Mapped[float | None] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = _ts()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssistantAttachment(Base):
    __tablename__ = "assistant_attachments"
    __table_args__ = (Index("idx_assistant_attachments_thread", "thread_id", "deleted_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    thread_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("internal_chat_threads.id", ondelete="CASCADE"), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _ts()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssistantArtifact(Base):
    __tablename__ = "assistant_artifacts"
    __table_args__ = (
        Index("idx_assistant_artifacts_thread", "thread_id"),
        Index("uq_assistant_artifacts_root_version", "root_id", "version", unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    thread_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("internal_chat_threads.id", ondelete="CASCADE"), nullable=False)
    # 061: append-only revision chain. The row where root_id == id is version 1 of the artifact;
    # every edit inserts a sibling row with the next version instead of overwriting a blob.
    root_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _ts()


class ProjectFolder(Base):
    __tablename__ = "project_folders"
    __table_args__ = (Index("idx_project_folders_project", "project_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    # 055: nested folders; null is a top-level folder under the project root.
    parent_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("project_folders.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _ts()


class ProjectFile(Base):
    __tablename__ = "project_files"
    __table_args__ = (Index("idx_project_files_project", "project_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'ready'"))
    # 054: the project-scoped KB document this upload was indexed into. Null means
    # not indexed (image or text-less payload); a failed ingestion keeps status
    # "failed" and leaves this null.
    kb_document_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("kb_documents.id", ondelete="SET NULL"))
    # 055: the containing folder; null is the project root.
    folder_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("project_folders.id", ondelete="SET NULL"))
    source_artifact_root_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _ts()


class NotificationAttempt(Base):
    __tablename__ = "notification_attempts"
    __table_args__ = (
        UniqueConstraint("operation_id", "attempt_number"),
        Index(
            "idx_notification_attempts_external_id",
            "external_id",
            postgresql_where="external_id IS NOT NULL",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    operation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("notification_operations.id"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    # Provider wamid returned when the attempt was accepted (`send_template`,
    # `deliver_message`); status callbacks correlate on it (F4 S1).
    external_id: Mapped[str | None] = mapped_column(String(255))
    # 085: provider delivery axis for this attempt (F4 S2).
    provider_status: Mapped[str | None] = mapped_column(Text)
    provider_error: Mapped[str | None] = mapped_column(Text)
    provider_status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    operation: Mapped[NotificationOperation] = relationship(back_populates="attempts_log")



class NotificationContext(Base):
    """One contextual responsibility of an outbound notification (091, F1-E1)."""

    __tablename__ = "notification_contexts"
    __table_args__ = (
        UniqueConstraint(
            "operation_id",
            "vigencia_id",
            name="uq_notification_contexts_operation_vigencia",
        ),
        Index("idx_notification_contexts_customer_state", "customer_id", "state"),
        Index(
            "idx_notification_contexts_expires_at",
            "expires_at",
            postgresql_where=text("expires_at IS NOT NULL"),
        ),
        CheckConstraint(
            "state IN ('pending_activation', 'active', 'expired', 'invalidated', 'cancelled')",
            name="ck_notification_contexts_state",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    operation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("notification_operations.id", ondelete="CASCADE"), nullable=False
    )
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("customers.id"), nullable=False
    )
    vigencia_id: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(
        String(30), nullable=False, default="pending_activation", server_default="pending_activation"
    )
    anchor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cap_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidation_reason: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ContextualResolution(Base):
    """Observation-mode contextual resolution log (091, F1-E1 S3)."""

    __tablename__ = "contextual_resolutions"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_contextual_resolutions_message"),
        Index("idx_contextual_resolutions_customer_created", "customer_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    customer_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("customers.id"))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decision: Mapped[str] = mapped_column(String(40), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(80))
    evidence_type: Mapped[str | None] = mapped_column(String(40))
    matched_context_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("notification_contexts.id", ondelete="SET NULL")
    )
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _ts()

class MetaTemplate(Base):
    """Read-only Meta template metadata snapshot (084_meta_templates.sql, S7)."""

    __tablename__ = "meta_templates"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    language: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    meta_template_id: Mapped[str] = mapped_column(Text, nullable=False)
    rejected_reason: Mapped[str | None] = mapped_column(Text)
    header: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    variable_count: Mapped[int] = mapped_column(Integer, nullable=False)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OpsHeartbeat(Base):
    """One persistent heartbeat row per ops process (082_ops_heartbeats.sql)."""

    __tablename__ = "ops_heartbeats"

    process: Mapped[str] = mapped_column(Text, primary_key=True)
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_detail: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class NotificationRecipient(Base):
    """Global notification recipient by category/channel (087_notification_recipients.sql)."""

    __tablename__ = "notification_recipients"
    __table_args__ = (
        UniqueConstraint(
            "category",
            "channel",
            "value",
            name="uq_notification_recipients_category_channel_value",
        ),
        CheckConstraint(
            "category IN ('emergencies', 'emergency_reminders', 'costs', 'operational')",
            name="ck_notification_recipients_category",
        ),
        CheckConstraint(
            "channel IN ('whatsapp', 'email')",
            name="ck_notification_recipients_channel",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
