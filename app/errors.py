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
* `error.message` is sanitized; `detail` is not rewritten. Anything that looks
  like internals (multi-line text, a stack, SQL, a credential word) falls back to
  the code's safe default message.
"""

from __future__ import annotations

import json
import re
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

_MAX_MESSAGE_CHARS = 240
_LEAK_PATTERN = re.compile(
    # stack / driver / SQL text, including SQL without whitespace (SELECT*FROM)
    r"traceback|\bselect\b.*\bfrom\b|\binsert\s+into\b|\bupdate\s+\w+\s+set\b"
    r"|\bdelete\s+from\b|\bdrop\s+table\b|\btruncate\b|\bline\s+\d+\b"
    r"|connection (?:refused|reset|to server)"
    # internal exception class names (KeyError, OperationalError, IntegrityError)
    r"|\b[A-Z][A-Za-z0-9_]*(?:Error|Exception)\b"
    # credentials and connection strings
    # fail-closed on credential words: a paraphrase such as "password is hunter2" has
    # no punctuation to key on, so any credential word sends the sanitized message to
    # the code default (detail keeps the original text untouched)
    r"|password|passwd|\bpwd\b|secret|token|api[\s_-]?key"
    r"|\b(?:basic|bearer|digest|negotiate)\s+\S"
    r"|api[_-]?key|postgresql://|psycopg|sqlalchemy|sqlite"
    # filesystem paths and addresses
    r"|/(?:app|srv|opt|home|usr|var|etc|root)/|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b",
    re.IGNORECASE,
)


def _is_protocol_path(path: str) -> bool:
    if path in _PROTOCOL_PATHS or path.startswith("/mcp/"):
        return True
    return path.startswith(_PROTOCOL_PREFIXES)


def sanitize_message(raw: object, spec: ErrorSpec) -> str:
    """Return `raw` when it is a short single-line safe message, else the code's default.

    The new channel never carries internals: a multi-line text, a stack, SQL or
    a credential word falls back to the code's safe default message. `detail` is
    not affected by this function.
    """
    if not isinstance(raw, str):
        return spec.default_message
    text = raw.strip()
    if not text or len(text) > _MAX_MESSAGE_CHARS:
        return spec.default_message
    if any(ord(char) < 32 for char in text):
        return spec.default_message
    if _LEAK_PATTERN.search(text):
        return spec.default_message
    return text


def error_payload(code: ErrorCode, message: object = None) -> dict:
    """Build the `error` object for one code (sanitized message included)."""
    spec = ERROR_SPECS[code]
    return {
        "code": code.value,
        "message": sanitize_message(message, spec),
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

    def __init__(self, message: str | None = None) -> None:
        if not isinstance(self.code, ErrorCode):
            raise TypeError("DomainError subclasses must declare an ErrorCode as `code`")
        spec = ERROR_SPECS[self.code]
        self.message = sanitize_message(message, spec)
        super().__init__(self.message)

    @property
    def status_code(self) -> int:
        if self.http_status is not None:
            return self.http_status
        return ERROR_SPECS[self.code].http_status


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


def _detail_message(detail: object) -> object:
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict):
        return detail.get("message")
    return None


def error_from_exception(exc: BaseException) -> dict | None:
    """Translate a recognised exception into the `error` object, else `None`."""
    if isinstance(exc, DomainError):
        return error_payload(exc.code, exc.message)
    if isinstance(exc, StarletteHTTPException):
        code = _detail_code(exc.detail) or _code_for_status(exc.status_code)
        return error_payload(code, _detail_message(exc.detail))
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
        body["error"] = error_from_exception(exc)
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
