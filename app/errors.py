"""Programmatic error contract for the Lumat HTTP API (F3 U0; P-11, T-07, T-08).

The `error` channel is **additive**. Every existing response keeps its status
code, its `detail` field (type, content and structure) and its HTTP headers
exactly as the route produced them; the handlers installed here only append a
top-level `error` object:

    {"detail": "unauthorized",
     "error": {"code": "UNAUTHENTICATED", "message": "unauthorized",
               "category": "permission", "retryable": false,
               "retry_class": "after_input"}}

Why a channel and not a rewrite of `detail` (D-5): `detail` is consumed as a
string by the panel frontend, the assistant surface and the MCP tool errors, so
changing its type is a breaking contract change, not an additive one. The stable
code lives in `error.code`; the legacy structured codes (`detail={"code": ...}`)
are mapped to their canonical upper-snake identifier without touching `detail`.

Scope decisions taken here (design §G.2, §J U0):

* Protocol surfaces (`/mcp`, the OAuth endpoints and their RFC 9728/8414
  discovery documents) are **never** enveloped: their bodies are part of a wire
  protocol, and the MCP 401 already uses an `error` key with a string value.
* Unknown exceptions are **not** caught: a 500 stays the framework's plain
  `Internal Server Error`, so an internal failure is never disguised as a
  domain answer and no stack, SQL or credential leaks through the new channel.
* The envelope on **legacy** responses (routes that raise `HTTPException` or a
  validation error) is opt-in per path: 103 existing assertions (across 26 test files) pin the exact
  error body (`response.json() == {"detail": ...}`), so adding a key to every
  route would break the contract those consumers encode. `create_app()` installs
  the handlers with an empty allow-list (no existing response changes); routed
  units add their paths as they migrate, and U12 reconciles the pinned bodies.
  `DomainError` is a new type no existing route raises, so it always carries the
  channel.
* `error.message` is **always** the code's vetted default message: no route text,
  no exception text and no free-form paraphrase ever enters the channel. A word
  blacklist is not a boundary ("passcode is hunter2" or "PIN is 1234" carry no
  punctuation to key on), so the channel carries no dynamic text at all. The
  descriptive message stays in `detail`, which is not rewritten (D-5).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum

from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ErrorCategory(str, Enum):
    """What kind of refusal this is, for programmatic branching."""

    VALIDATION = "validation"
    PERMISSION = "permission"
    CONFLICT = "conflict"
    LIMIT = "limit"
    STATE = "state"
    NOT_FOUND = "not_found"
    INTERNAL = "internal"


class ErrorRetryClass(str, Enum):
    """How a caller may retry: unchanged, after fixing input, or not blindly."""

    SAFE = "safe"
    AFTER_INPUT = "after_input"
    UNKNOWN_OUTCOME = "unknown_outcome"


class ErrorCode(str, Enum):
    """Stable error identifiers. Names are upper snake and equal to their value."""

    # Generic HTTP-status identifiers (used when a route has no structured code).
    BAD_REQUEST = "BAD_REQUEST"
    PAYMENT_REQUIRED = "PAYMENT_REQUIRED"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    CONFLICT = "CONFLICT"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"

    # Host identifiers of the codes the routes already emit in `detail["code"]`.
    INVALID_LIFECYCLE = "INVALID_LIFECYCLE"
    REQUEST_ID_REUSED = "REQUEST_ID_REUSED"
    NEW_CYCLE_CONFIRMATION_REQUIRED = "NEW_CYCLE_CONFIRMATION_REQUIRED"
    INVALID_TIMEZONE = "INVALID_TIMEZONE"
    CUSTOMER_ARCHIVED = "CUSTOMER_ARCHIVED"
    TECHNICIAN_UNAVAILABLE = "TECHNICIAN_UNAVAILABLE"
    NOTIFICATION_NOT_RETRYABLE = "NOTIFICATION_NOT_RETRYABLE"
    INVALID_LOCAL_TIME = "INVALID_LOCAL_TIME"
    APPOINTMENT_CONFLICT = "APPOINTMENT_CONFLICT"
    VISIT_STATE_UNAVAILABLE = "VISIT_STATE_UNAVAILABLE"
    UNLINKED_APPOINTMENT = "UNLINKED_APPOINTMENT"
    TEMPLATE_POLICY_REJECTED = "TEMPLATE_POLICY_REJECTED"
    RESEND_COOLDOWN = "RESEND_COOLDOWN"
    PUSH_SUBSCRIPTION_OWNED_BY_ANOTHER_USER = "PUSH_SUBSCRIPTION_OWNED_BY_ANOTHER_USER"
    PHONE_EXISTS = "PHONE_EXISTS"
    NOTIFICATION_FAILED = "NOTIFICATION_FAILED"
    MISSING_TEMPLATE_VARIABLE = "MISSING_TEMPLATE_VARIABLE"
    INVALID_SCHEDULE = "INVALID_SCHEDULE"
    INVALID_RECIPIENTS = "INVALID_RECIPIENTS"
    INVALID_RANGE = "INVALID_RANGE"
    INVALID_PHONE = "INVALID_PHONE"
    INVALID_PAYLOAD = "INVALID_PAYLOAD"
    INVALID_CASE = "INVALID_CASE"
    # Case write contract (F3 U1: P-13 vocabulary, P-07 amount, service text)
    INVALID_CASE_STATUS = "INVALID_CASE_STATUS"
    INVALID_CASE_PRIORITY = "INVALID_CASE_PRIORITY"
    INVALID_AMOUNT = "INVALID_AMOUNT"
    INVALID_SERVICE = "INVALID_SERVICE"
    # Responsible eligibility (F3 U4: S4 cases/conversations)
    INELIGIBLE_RESPONSIBLE = "INELIGIBLE_RESPONSIBLE"
    # Technician eligibility and schedule configuration (F3 U5: S4, S16/D-3)
    INELIGIBLE_TECHNICIAN = "INELIGIBLE_TECHNICIAN"
    TECHNICIAN_NOT_CONFIGURED = "TECHNICIAN_NOT_CONFIGURED"
    TECHNICIAN_NOT_FOUND = "TECHNICIAN_NOT_FOUND"
    # User lifecycle (F3 U6: S6, S15/D-2)
    USER_DELETE_BLOCKED = "USER_DELETE_BLOCKED"
    EMPTY_PROFILE_FIELD = "EMPTY_PROFILE_FIELD"
    DUPLICATE_RECIPIENT = "DUPLICATE_RECIPIENT"

    # Recipient validation codes (services/notification_recipients.py, HTTP 422)
    INVALID_RECIPIENT = "INVALID_RECIPIENT"
    INVALID_CATEGORY = "INVALID_CATEGORY"
    INVALID_NAME = "INVALID_NAME"
    INVALID_CHANNEL = "INVALID_CHANNEL"
    INVALID_VALUE = "INVALID_VALUE"

    # Retry rejection reasons (services/conversations.py RETRY_REASON_DETAILS)
    MESSAGE_OUTCOME_UNKNOWN = "MESSAGE_OUTCOME_UNKNOWN"
    MESSAGE_IN_PROGRESS = "MESSAGE_IN_PROGRESS"
    MESSAGE_NOT_FAILED = "MESSAGE_NOT_FAILED"
    TEMPLATE_REQUIRES_TEMPLATE_FLOW = "TEMPLATE_REQUIRES_TEMPLATE_FLOW"
    CUSTOMER_MERGED = "CUSTOMER_MERGED"
    CONVERSATION_CLOSED = "CONVERSATION_CLOSED"
    CONVERSATION_NOT_HUMAN = "CONVERSATION_NOT_HUMAN"
    REPLY_WINDOW_EXPIRED = "REPLY_WINDOW_EXPIRED"
    ORIGINAL_RECIPIENT_UNKNOWN = "ORIGINAL_RECIPIENT_UNKNOWN"
    RECIPIENT_CHANGED = "RECIPIENT_CHANGED"
    MEDIA_NOT_SUPPORTED = "MEDIA_NOT_SUPPORTED"
    MEDIA_UNAVAILABLE = "MEDIA_UNAVAILABLE"
    EXPECTED_STATUS_MISMATCH = "EXPECTED_STATUS_MISMATCH"
    RETRY_OUTCOME_UNAVAILABLE = "RETRY_OUTCOME_UNAVAILABLE"
    DELIVERY_FAILED = "DELIVERY_FAILED"


@dataclass(frozen=True)
class ErrorSpec:
    """The static description of one code: category, retry hint, safe message."""

    category: ErrorCategory
    retry_class: ErrorRetryClass
    default_message: str
    http_status: int

    @property
    def retryable(self) -> bool:
        return self.retry_class is ErrorRetryClass.SAFE


def _spec(
    category: ErrorCategory,
    retry_class: ErrorRetryClass,
    default_message: str,
    http_status: int,
) -> ErrorSpec:
    return ErrorSpec(
        category=category,
        retry_class=retry_class,
        default_message=default_message,
        http_status=http_status,
    )


_C = ErrorCategory
_R = ErrorRetryClass

ERROR_SPECS: dict[ErrorCode, ErrorSpec] = {
    # Generic status identifiers
    ErrorCode.BAD_REQUEST: _spec(_C.VALIDATION, _R.AFTER_INPUT, "bad request", 400),
    ErrorCode.PAYMENT_REQUIRED: _spec(_C.PERMISSION, _R.AFTER_INPUT, "payment required", 402),
    ErrorCode.UNAUTHENTICATED: _spec(_C.PERMISSION, _R.AFTER_INPUT, "authentication required", 401),
    ErrorCode.FORBIDDEN: _spec(_C.PERMISSION, _R.AFTER_INPUT, "permission denied", 403),
    ErrorCode.NOT_FOUND: _spec(_C.NOT_FOUND, _R.AFTER_INPUT, "not found", 404),
    ErrorCode.METHOD_NOT_ALLOWED: _spec(_C.VALIDATION, _R.AFTER_INPUT, "method not allowed", 405),
    ErrorCode.CONFLICT: _spec(_C.CONFLICT, _R.AFTER_INPUT, "conflict", 409),
    ErrorCode.PAYLOAD_TOO_LARGE: _spec(_C.LIMIT, _R.AFTER_INPUT, "payload too large", 413),
    ErrorCode.VALIDATION_ERROR: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid request", 422),
    ErrorCode.RATE_LIMITED: _spec(_C.LIMIT, _R.SAFE, "too many requests", 429),
    ErrorCode.INTERNAL_ERROR: _spec(_C.INTERNAL, _R.UNKNOWN_OUTCOME, "internal error", 500),
    ErrorCode.SERVICE_UNAVAILABLE: _spec(_C.INTERNAL, _R.SAFE, "service unavailable", 503),
    # Legacy structured codes already emitted by the routes in detail["code"]
    ErrorCode.INVALID_LIFECYCLE: _spec(_C.STATE, _R.AFTER_INPUT, "invalid lifecycle", 409),
    ErrorCode.REQUEST_ID_REUSED: _spec(_C.CONFLICT, _R.AFTER_INPUT, "request id reused", 409),
    ErrorCode.NEW_CYCLE_CONFIRMATION_REQUIRED: _spec(
        _C.CONFLICT, _R.AFTER_INPUT, "new cycle confirmation required", 409
    ),
    ErrorCode.INVALID_TIMEZONE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid timezone", 400),
    ErrorCode.CUSTOMER_ARCHIVED: _spec(_C.STATE, _R.AFTER_INPUT, "customer is archived", 409),
    ErrorCode.TECHNICIAN_UNAVAILABLE: _spec(_C.CONFLICT, _R.AFTER_INPUT, "technician unavailable", 409),
    ErrorCode.NOTIFICATION_NOT_RETRYABLE: _spec(
        _C.STATE, _R.AFTER_INPUT, "notification is not retryable", 409
    ),
    ErrorCode.INVALID_LOCAL_TIME: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid local time", 400),
    ErrorCode.APPOINTMENT_CONFLICT: _spec(_C.CONFLICT, _R.AFTER_INPUT, "appointment conflict", 409),
    ErrorCode.VISIT_STATE_UNAVAILABLE: _spec(
        _C.STATE, _R.AFTER_INPUT, "visit state unavailable", 409
    ),
    ErrorCode.UNLINKED_APPOINTMENT: _spec(_C.STATE, _R.AFTER_INPUT, "unlinked appointment", 400),
    ErrorCode.TEMPLATE_POLICY_REJECTED: _spec(
        _C.CONFLICT, _R.AFTER_INPUT, "template policy rejected", 409
    ),
    ErrorCode.RESEND_COOLDOWN: _spec(_C.LIMIT, _R.SAFE, "resend cooldown", 429),
    ErrorCode.PUSH_SUBSCRIPTION_OWNED_BY_ANOTHER_USER: _spec(
        _C.CONFLICT, _R.AFTER_INPUT, "push subscription belongs to another user", 409
    ),
    ErrorCode.PHONE_EXISTS: _spec(_C.CONFLICT, _R.AFTER_INPUT, "phone already exists", 409),
    ErrorCode.NOTIFICATION_FAILED: _spec(_C.INTERNAL, _R.SAFE, "notification failed", 502),
    ErrorCode.MISSING_TEMPLATE_VARIABLE: _spec(
        _C.VALIDATION, _R.AFTER_INPUT, "missing template variable", 422
    ),
    ErrorCode.INVALID_SCHEDULE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid schedule", 400),
    ErrorCode.INVALID_RECIPIENTS: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid recipients", 422),
    ErrorCode.INVALID_RANGE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid range", 400),
    ErrorCode.INVALID_PHONE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid phone", 422),
    ErrorCode.INVALID_PAYLOAD: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid payload", 422),
    ErrorCode.INVALID_CASE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid case", 400),
    # Case write contract (F3 U1): every refusal is a 422 and the message stays static.
    ErrorCode.INVALID_CASE_STATUS: _spec(
        _C.VALIDATION, _R.AFTER_INPUT, "invalid case status", 422
    ),
    ErrorCode.INVALID_CASE_PRIORITY: _spec(
        _C.VALIDATION, _R.AFTER_INPUT, "invalid case priority", 422
    ),
    ErrorCode.INVALID_AMOUNT: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid amount", 422),
    ErrorCode.INVALID_SERVICE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid service", 422),
    ErrorCode.INELIGIBLE_RESPONSIBLE: _spec(
        _C.VALIDATION, _R.AFTER_INPUT, "ineligible responsible", 422
    ),
    ErrorCode.INELIGIBLE_TECHNICIAN: _spec(
        _C.VALIDATION, _R.AFTER_INPUT, "ineligible technician", 422
    ),
    ErrorCode.TECHNICIAN_NOT_CONFIGURED: _spec(
        _C.VALIDATION, _R.AFTER_INPUT, "technician not configured", 422
    ),
    ErrorCode.TECHNICIAN_NOT_FOUND: _spec(
        _C.NOT_FOUND, _R.AFTER_INPUT, "technician not found", 404
    ),
    ErrorCode.USER_DELETE_BLOCKED: _spec(
        _C.CONFLICT, _R.AFTER_INPUT, "user delete blocked", 409
    ),
    ErrorCode.EMPTY_PROFILE_FIELD: _spec(_C.VALIDATION, _R.AFTER_INPUT, "empty profile field", 400),
    ErrorCode.DUPLICATE_RECIPIENT: _spec(_C.CONFLICT, _R.AFTER_INPUT, "duplicate recipient", 422),
    # Recipient validation (all mapped to HTTP 422 by the panel route)
    ErrorCode.INVALID_RECIPIENT: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid recipient", 422),
    ErrorCode.INVALID_CATEGORY: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid category", 422),
    ErrorCode.INVALID_NAME: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid name", 422),
    ErrorCode.INVALID_CHANNEL: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid channel", 422),
    ErrorCode.INVALID_VALUE: _spec(_C.VALIDATION, _R.AFTER_INPUT, "invalid value", 422),
    # Retry rejection reasons (status mirrors conversations.RETRY_REASON_HTTP_STATUS)
    ErrorCode.MESSAGE_OUTCOME_UNKNOWN: _spec(_C.STATE, _R.UNKNOWN_OUTCOME, "message outcome unknown", 409),
    ErrorCode.MESSAGE_IN_PROGRESS: _spec(_C.CONFLICT, _R.SAFE, "message in progress", 409),
    ErrorCode.MESSAGE_NOT_FAILED: _spec(_C.STATE, _R.AFTER_INPUT, "message not failed", 409),
    ErrorCode.TEMPLATE_REQUIRES_TEMPLATE_FLOW: _spec(_C.STATE, _R.AFTER_INPUT, "template requires template flow", 422),
    ErrorCode.CUSTOMER_MERGED: _spec(_C.STATE, _R.AFTER_INPUT, "customer merged", 409),
    ErrorCode.CONVERSATION_CLOSED: _spec(_C.STATE, _R.AFTER_INPUT, "conversation closed", 422),
    ErrorCode.CONVERSATION_NOT_HUMAN: _spec(_C.STATE, _R.AFTER_INPUT, "conversation not human", 422),
    ErrorCode.REPLY_WINDOW_EXPIRED: _spec(_C.LIMIT, _R.AFTER_INPUT, "reply window expired", 422),
    ErrorCode.ORIGINAL_RECIPIENT_UNKNOWN: _spec(_C.STATE, _R.AFTER_INPUT, "original recipient unknown", 422),
    ErrorCode.RECIPIENT_CHANGED: _spec(_C.CONFLICT, _R.AFTER_INPUT, "recipient changed", 409),
    ErrorCode.MEDIA_NOT_SUPPORTED: _spec(_C.VALIDATION, _R.AFTER_INPUT, "media not supported", 422),
    ErrorCode.MEDIA_UNAVAILABLE: _spec(_C.STATE, _R.AFTER_INPUT, "media unavailable", 422),
    ErrorCode.EXPECTED_STATUS_MISMATCH: _spec(_C.CONFLICT, _R.AFTER_INPUT, "expected status mismatch", 409),
    ErrorCode.RETRY_OUTCOME_UNAVAILABLE: _spec(_C.STATE, _R.UNKNOWN_OUTCOME, "retry outcome unavailable", 409),
    ErrorCode.DELIVERY_FAILED: _spec(_C.INTERNAL, _R.SAFE, "delivery failed", 502),
}

# The lower-snake strings the routes already use in `detail["code"]` (and the
# upper-snake names of the same codes) both resolve to the canonical identifier.
_LEGACY_CODE_ALIASES: dict[str, ErrorCode] = {}
for _code in ErrorCode:
    _LEGACY_CODE_ALIASES[_code.value.lower()] = _code
    _LEGACY_CODE_ALIASES[_code.value] = _code

_CODE_BY_STATUS: dict[int, ErrorCode] = {
    400: ErrorCode.BAD_REQUEST,
    401: ErrorCode.UNAUTHENTICATED,
    402: ErrorCode.PAYMENT_REQUIRED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    409: ErrorCode.CONFLICT,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMITED,
    500: ErrorCode.INTERNAL_ERROR,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}

# Paths whose responses belong to a wire protocol and must stay byte-identical:
# the MCP transport and the OAuth resource/authorization-server surfaces.
_PROTOCOL_PREFIXES = ("/oauth/", "/.well-known/oauth-")
_PROTOCOL_PATHS = ("/mcp",)

def _is_protocol_path(path: str) -> bool:
    if path in _PROTOCOL_PATHS or path.startswith("/mcp/"):
        return True
    return path.startswith(_PROTOCOL_PREFIXES)


def error_payload(code: ErrorCode) -> dict:
    """Build the `error` object for one code.

    `message` is **always** the code's vetted default message: no route text, no
    exception text and no free-form paraphrase ever enters this channel. A word
    blacklist is not a boundary (natural-language disclosures like
    "passcode is hunter2" or "PIN is 1234" have no punctuation to key on), so the
    channel simply carries no dynamic text. The descriptive message stays in
    `detail`, which is untouched (D-5).
    """
    spec = ERROR_SPECS[code]
    return {
        "code": code.value,
        "message": spec.default_message,
        "category": spec.category.value,
        "retryable": spec.retryable,
        "retry_class": spec.retry_class.value,
    }


class DomainError(Exception):
    """Base class for a domain refusal that the HTTP layer translates.

    Subclasses declare `code` (and normally `http_status`). The routed units of
    F3 raise these from the domain services instead of hand-building responses.
    """

    code: ErrorCode = ErrorCode.INVALID_PAYLOAD
    http_status: int | None = None

    def __init__(self, message: str | None = None, *, details: dict | None = None) -> None:
        if not isinstance(self.code, ErrorCode):
            raise TypeError("DomainError subclasses must declare an ErrorCode as `code`")
        spec = ERROR_SPECS[self.code]
        # `detail` carries the descriptive text (authored in code, like every legacy
        # `HTTPException.detail`); the `error` channel carries only the vetted default.
        self.message = message or spec.default_message
        self.details = details
        super().__init__(self.message)

    @property
    def status_code(self) -> int:
        if self.http_status is not None:
            return self.http_status
        return ERROR_SPECS[self.code].http_status


class CodedDomainError(DomainError):
    """A `DomainError` whose code an adapter supplies at construction.

    Domain services keep raising their own typed errors (so existing consumers
    stay intact); the HTTP adapter maps a recognised code onto the error
    catalog with this class, which always carries the U0 `error` channel.
    """

    def __init__(self, code: ErrorCode, message: str | None = None, *, details: dict | None = None) -> None:
        self.code = code
        super().__init__(message, details=details)


def _code_for_status(status_code: int) -> ErrorCode:
    code = _CODE_BY_STATUS.get(status_code)
    if code is not None:
        return code
    return ErrorCode.INTERNAL_ERROR if status_code >= 500 else ErrorCode.BAD_REQUEST


def _detail_code(detail: object) -> ErrorCode | None:
    if isinstance(detail, dict):
        raw = detail.get("code")
        if isinstance(raw, str):
            return _LEGACY_CODE_ALIASES.get(raw.strip().lower()) or _LEGACY_CODE_ALIASES.get(
                raw.strip()
            )
    return None


def error_from_exception(exc: BaseException) -> dict | None:
    """Translate a recognised exception into the `error` object, else `None`."""
    if isinstance(exc, DomainError):
        return error_payload(exc.code)
    if isinstance(exc, StarletteHTTPException):
        code = _detail_code(exc.detail) or _code_for_status(exc.status_code)
        return error_payload(code)
    if isinstance(exc, RequestValidationError):
        return error_payload(ErrorCode.VALIDATION_ERROR)
    return None


def _merge_error_channel(response, payload: dict):
    """Return `response` with `error` appended to its JSON body.

    Anything that is not a JSON object body is returned untouched: the envelope
    never rewrites a response it does not understand.
    """
    try:
        body = json.loads(response.body)
    except Exception:
        return response
    if not isinstance(body, dict):
        return response
    merged = dict(body)
    merged["error"] = payload
    new_response = JSONResponse(merged, status_code=response.status_code)
    for key, value in response.headers.items():
        if key.lower() in {"content-length", "content-type"}:
            continue
        new_response.headers[key] = value
    return new_response


async def _domain_error_handler(request: Request, exc: DomainError):
    body = {"detail": exc.message}
    if not _is_protocol_path(request.url.path):
        payload = error_from_exception(exc)
        if getattr(exc, "details", None) is not None:
            payload = {**payload, "details": exc.details}
        body["error"] = payload
    return JSONResponse(body, status_code=exc.status_code)


async def _http_exception_handler(request: Request, exc: StarletteHTTPException):
    response = await http_exception_handler(request, exc)
    if not _envelope_enabled(request):
        return response
    payload = error_from_exception(exc)
    if payload is None:
        return response
    return _merge_error_channel(response, payload)


async def _validation_exception_handler(request: Request, exc: RequestValidationError):
    response = await request_validation_exception_handler(request, exc)
    if not _envelope_enabled(request):
        return response
    return _merge_error_channel(response, error_from_exception(exc))


def _envelope_enabled(request: Request) -> bool:
    """True when this request path opted in to the legacy-response envelope."""
    path = request.url.path
    if _is_protocol_path(path):
        return False
    allowed = getattr(request.app.state, "error_envelope_paths", frozenset())
    if path in allowed:
        return True
    return any(path.startswith(f"{prefix.rstrip('/')}/") for prefix in allowed)


def install_error_handlers(app: FastAPI, *, envelope_paths=()) -> None:
    """Install the error handlers.

    `envelope_paths` is the opt-in allow-list of path prefixes whose **legacy**
    responses (`HTTPException`, validation errors) gain the `error` object. It is
    empty by default: existing bodies stay byte-identical until a routed unit
    migrates its paths (and updates the pinned assertions).
    """
    app.state.error_envelope_paths = frozenset(envelope_paths or ())
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
