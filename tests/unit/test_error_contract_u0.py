"""F3 U0 — base del contrato programático de errores (S20, P-11, T-07, T-08).

The `error` channel is additive: every existing response keeps its status, its
`detail` (type, content, structure) and its headers byte-for-byte, and protocol
surfaces (MCP / OAuth) are left exactly as they are (D-5).

Because 103 existing assertions pin the exact error body
(`response.json() == {"detail": ...}`), the envelope on legacy responses is
opt-in per path: `create_app()` installs the handlers with an empty allow-list.
`DomainError` is a new type, so it always carries the channel.
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.errors import (
    ERROR_SPECS,
    DomainError,
    ErrorCategory,
    ErrorCode,
    ErrorRetryClass,
    error_from_exception,
    error_payload,
    install_error_handlers,
)
from app.main import create_app


class _ArchivedCustomer(DomainError):
    code = ErrorCode.CUSTOMER_ARCHIVED
    http_status = 409


class _LeakyDomainError(DomainError):
    code = ErrorCode.INVALID_CASE
    http_status = 422


class _Body(BaseModel):
    username: str
    password: str


def _probe_client(route_impl, path: str = "/probe", *, envelope: bool = True) -> TestClient:
    app = FastAPI()
    install_error_handlers(app, envelope_paths={path} if envelope else ())
    app.add_api_route(path, route_impl, methods=["GET"])
    return TestClient(app, raise_server_exceptions=False)


# 1. Error de dominio reconocido (siempre, sin opt-in: el tipo es nuevo)
def test_domain_error_is_recognised_and_translated():
    def probe():
        raise _ArchivedCustomer("customer is archived")

    response = _probe_client(probe, envelope=False).get("/probe")

    assert response.status_code == 409
    body = response.json()
    assert body["detail"] == "customer is archived"
    assert body["error"] == {
        "code": "CUSTOMER_ARCHIVED",
        "message": "customer is archived",
        "category": "state",
        "retryable": False,
        "retry_class": "after_input",
    }


# 2. Conservación de detail como string (pin de contrato en la app real)
def test_real_app_unauthorized_body_is_unchanged():
    client = TestClient(create_app())

    response = client.get("/panel/api/me")

    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}


# 3. Conservación de detail estructurado
def test_structured_detail_dict_is_preserved_and_coded():
    original_detail = {"code": "customer_archived", "message": "cliente archivado"}

    def probe():
        raise HTTPException(status_code=409, detail=original_detail)

    response = _probe_client(probe).get("/probe")

    assert response.status_code == 409
    body = response.json()
    assert body["detail"] == original_detail
    assert body["error"]["code"] == "CUSTOMER_ARCHIVED"
    assert body["error"]["category"] == "state"
    # the channel carries the catalog default, never the route text (which stays in detail)
    assert body["error"]["message"] == "customer is archived"


# 4. Conservación del status HTTP
@pytest.mark.parametrize(
    ("status_code", "expected_code"),
    [
        (400, "BAD_REQUEST"),
        (402, "PAYMENT_REQUIRED"),
        (403, "FORBIDDEN"),
        (404, "NOT_FOUND"),
        (405, "METHOD_NOT_ALLOWED"),
        (409, "CONFLICT"),
        (413, "PAYLOAD_TOO_LARGE"),
        (429, "RATE_LIMITED"),
        (503, "SERVICE_UNAVAILABLE"),
    ],
)
def test_status_code_is_preserved(status_code, expected_code):
    def probe():
        raise HTTPException(status_code=status_code, detail="nope")

    response = _probe_client(probe).get("/probe")

    assert response.status_code == status_code
    body = response.json()
    assert body["detail"] == "nope"
    assert body["error"]["code"] == expected_code


# 5. Conservación de encabezados relevantes
def test_headers_are_preserved():
    def probe():
        raise HTTPException(
            status_code=429,
            detail="rate limited",
            headers={"Retry-After": "30", "WWW-Authenticate": 'Bearer realm="panel"'},
        )

    response = _probe_client(probe).get("/probe")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "30"
    assert response.headers["www-authenticate"] == 'Bearer realm="panel"'
    assert response.json()["error"]["code"] == "RATE_LIMITED"


# 6. Compatibilidad de respuestas 401 y 403
def test_forbidden_detail_and_code_are_compatible():
    def probe():
        raise HTTPException(status_code=403, detail="admin role required")

    response = _probe_client(probe).get("/probe")

    assert response.status_code == 403
    body = response.json()
    assert body["detail"] == "admin role required"
    assert body["error"]["code"] == "FORBIDDEN"
    assert body["error"]["category"] == "permission"


# 7. Compatibilidad de validaciones 422 (estructura histórica de FastAPI intacta)
def test_real_app_validation_error_body_is_unchanged():
    client = TestClient(create_app())

    response = client.post("/panel/api/login", json={"username": "only-a-username"})

    assert response.status_code == 422
    body = response.json()
    assert set(body) == {"detail"}
    assert isinstance(body["detail"], list)
    first = body["detail"][0]
    assert first["type"] == "missing"
    assert first["loc"] == ["body", "password"]
    # D-5: the historical FastAPI body (which includes `input`) is not rewritten in U0
    assert "input" in first


def test_opted_in_validation_error_adds_only_the_error_channel():
    app = FastAPI()
    install_error_handlers(app, envelope_paths={"/probe"})

    def probe(body: _Body):
        return {"ok": True}

    app.add_api_route("/probe", probe, methods=["POST"])

    response = TestClient(app).post("/probe", json={"username": "only-a-username"})

    assert response.status_code == 422
    body = response.json()
    assert body["detail"][0]["loc"] == ["body", "password"]
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["category"] == "validation"
    assert body["error"]["retry_class"] == "after_input"
    assert "only-a-username" not in body["error"]["message"]


# 8. Sanitización del nuevo canal error (detail no se toca)
def test_error_channel_is_sanitized_while_detail_stays_untouched():
    leaky = "Traceback (most recent call last):\n  File x\nSELECT * FROM users WHERE password='x'"

    def probe():
        raise HTTPException(status_code=500, detail=leaky)

    response = _probe_client(probe).get("/probe")

    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == leaky
    assert body["error"]["code"] == "INTERNAL_ERROR"
    message = body["error"]["message"]
    for leak in ("Traceback", "SELECT", "password", "\n"):
        assert leak not in message
    assert message == "internal error"


def test_domain_error_message_is_sanitized():
    def probe():
        raise _LeakyDomainError("sql: SELECT password FROM users\nTraceback ...")

    response = _probe_client(probe).get("/probe")

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "INVALID_CASE"
    assert "SELECT" not in body["error"]["message"]
    assert "\n" not in body["error"]["message"]


# 9. Ausencia de modificaciones accidentales en respuestas exitosas
def test_successful_response_is_untouched():
    client = TestClient(create_app())

    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"status", "version", "commit"}
    assert "error" not in body


# 10. Ausencia de regresiones en contratos MCP / protocolos
def test_protocol_responses_returned_are_untouched():
    """A protocol response that is *returned* keeps its exact body and headers.

    The MCP transport answers an unauthenticated call with a returned (not raised)
    401 JSONResponse whose `error` key is a string; nothing in the error channel
    may rewrite a response the route already built.
    """
    app = FastAPI()
    install_error_handlers(app, envelope_paths=("/mcp",))

    def challenge():
        return JSONResponse(
            {"error": "unauthorized", "error_description": "bearer required"},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer realm="mcp"'},
        )

    app.add_api_route("/mcp", challenge, methods=["GET"])

    response = TestClient(app).get("/mcp")

    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized", "error_description": "bearer required"}
    assert response.headers["www-authenticate"] == 'Bearer realm="mcp"'


def test_protocol_paths_never_get_the_error_envelope_even_when_listed():
    app = FastAPI()
    install_error_handlers(app, envelope_paths={"/mcp", "/oauth/token"})

    def probe():
        raise HTTPException(status_code=401, detail="unauthorized")

    app.add_api_route("/mcp", probe, methods=["GET"])
    app.add_api_route("/oauth/token", probe, methods=["GET"])

    client = TestClient(app)
    for path in ("/mcp", "/oauth/token"):
        response = client.get(path)
        assert response.status_code == 401
        assert response.json() == {"detail": "unauthorized"}


def test_well_known_oauth_paths_are_excluded_even_when_listed():
    app = FastAPI()
    install_error_handlers(app, envelope_paths={"/.well-known/oauth-protected-resource"})

    def probe():
        raise HTTPException(status_code=401, detail="unauthorized")

    app.add_api_route("/.well-known/oauth-protected-resource", probe, methods=["GET"])

    response = TestClient(app).get("/.well-known/oauth-protected-resource")

    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}


# 11. Comportamiento seguro ante errores no reconocidos
def test_unknown_exception_is_not_captured_and_leaks_nothing():
    def probe():
        raise RuntimeError("boom: SELECT * FROM users")

    response = _probe_client(probe).get("/probe")

    assert response.status_code == 500
    text = response.text
    assert "boom" not in text
    assert "SELECT" not in text
    assert "Traceback" not in text


def test_unknown_route_404_body_is_unchanged_on_real_app():
    client = TestClient(create_app())

    response = client.get("/definitely-not-a-route")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_unknown_route_404_gains_error_only_when_opted_in():
    app = FastAPI()
    install_error_handlers(app, envelope_paths=("/probe",))
    app.add_api_route("/probe", lambda: {"ok": True}, methods=["GET"])

    client = TestClient(app)

    ok = client.get("/probe")
    assert ok.status_code == 200

    missing = client.get("/other")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Not Found"}


# Compatibilidad: la app real no anuncia el canal en respuestas existentes
def test_real_app_installs_handlers_with_empty_envelope_allow_list():
    app = create_app()

    assert getattr(app.state, "error_envelope_paths", None) == frozenset()


# Catálogo
def test_every_error_code_has_a_spec_and_upper_snake_name():
    from app.errors import ERROR_SPECS

    for code in ErrorCode:
        assert code.name == code.value
        assert code.value == code.value.upper()
        assert code in ERROR_SPECS
        spec = ERROR_SPECS[code]
        assert isinstance(spec.category, ErrorCategory)
        assert isinstance(spec.retry_class, ErrorRetryClass)
        assert spec.default_message


def test_error_payload_shape_for_importable_use():
    payload = error_payload(ErrorCode.CUSTOMER_ARCHIVED)

    assert payload["code"] == "CUSTOMER_ARCHIVED"
    assert payload["category"] == "state"
    assert payload["retryable"] is False
    assert payload["retry_class"] == "after_input"
    assert payload["message"] == "customer is archived"


_OWN_PARAPHRASES = (
    "la contraseña es hunter2",
    "el PIN es 4321",
    "credentiales usuario admin contraseña cazador9",
    "passcode is swordfish",
    "password is correct horse battery staple",
    "sesión caducada para usuario juan@example.com DNI 12345678A",
)


@pytest.mark.parametrize("raw", _OWN_PARAPHRASES)
def test_own_paraphrases_never_enter_the_error_channel(raw):
    def probe():
        raise HTTPException(status_code=500, detail=raw)

    body = _probe_client(probe).get("/probe").json()

    assert body["detail"] == raw
    assert body["error"]["message"] == "internal error"
    assert raw not in json.dumps(body["error"], ensure_ascii=False)


def test_conversation_closed_assignment_override_keeps_retry_catalog_status():
    """F3 U7 decision 2: assignment refuses a CLOSED conversation with 409 while
    the retry rejection keeps its 422 catalog entry and pin."""
    from app.services import conversations

    assert ERROR_SPECS[ErrorCode.CONVERSATION_CLOSED].http_status == 422
    assert conversations.RETRY_REASON_HTTP_STATUS["conversation_closed"] == 422
    error = conversations.ConversationClosedError()
    assert error.code is ErrorCode.CONVERSATION_CLOSED
    assert error.status_code == 409
    assert error_payload(ErrorCode.CONVERSATION_CLOSED)["code"] == "CONVERSATION_CLOSED"


def test_catalog_default_messages_are_static_safe_strings():
    import re

    # 57 from U0 + the 4 case-write codes U1 added (P-13 vocabulary, P-07 amount,
    # service text) + the U4 eligibility code (S4 INELIGIBLE_RESPONSIBLE) + the
    # 3 U5 technician codes (S4/S16: INELIGIBLE_TECHNICIAN, TECHNICIAN_NOT_CONFIGURED,
    # TECHNICIAN_NOT_FOUND) + the U6 user-deletion code (S6 USER_DELETE_BLOCKED).
    assert len(list(ErrorCode)) == len(ERROR_SPECS) == 66
    for code, spec in ERROR_SPECS.items():
        assert re.fullmatch(r"[a-z]+(?: [a-z]+)*", spec.default_message), (code, spec.default_message)


def test_error_payload_rejects_dynamic_message_and_sanitizer_symbols():
    import app.errors as errors

    assert not hasattr(errors, "sanitize_message")
    assert "_LEAK_PATTERN" not in vars(errors)
    with pytest.raises(TypeError):
        error_payload(ErrorCode.NOT_FOUND, "password is hunter2")


def test_error_from_exception_returns_none_for_unrecognised_types():
    assert error_from_exception(ValueError("x")) is None
    assert error_from_exception(RuntimeError("x")) is None


# Regresiones exigidas por la verificación independiente de U0
_DYNAMIC_TEXT = (
    # credentials in any phrasing: a word blacklist cannot cover these, which is why
    # the channel carries no dynamic text at all
    "password is hunter2",
    "password is 'hunter2'",
    "password hunter2",
    "new password hunter2",
    "set password to hunter2",
    "your password was set to hunter2",
    "Password hint: use hunter2",
    "credentials: user=admin password is hunter2",
    "credentials: user=admin hunter2",
    "password was 'hunter2'",
    "password=hunter2",
    "password: hunter2",
    "password 'hunter2'",
    "password = hunter2",
    "password:\thunter2",
    "password:correct horse battery staple",
    "passcode is hunter2",
    "PIN is 1234",
    "Authorization: hunter2",
    "Authorization: Basic dXNlcjpwYXNz",
    "token expired for sk-live-1234",
    "api key is sk-live-1234",
    "api_key=sk-live-1234",
    # internals
    "KeyError: 'customer_id'",
    "psycopg2.OperationalError: connection refused at 10.0.0.5:6006",
    "IntegrityError: duplicate key value violates unique constraint",
    "SELECT*FROM users",
    "SELECT * FROM users WHERE password='x'",
    "/app/services/customers.py line 42",
)


def test_error_message_is_always_the_catalog_default():
    for code in ErrorCode:
        assert error_payload(code)["message"] == ERROR_SPECS[code].default_message


def test_no_dynamic_text_reaches_the_error_channel_over_http():
    for raw in _DYNAMIC_TEXT:

        def probe(detail=raw):
            raise HTTPException(status_code=500, detail=detail)

        response = _probe_client(probe).get("/probe")

        body = response.json()
        assert body["detail"] == raw  # D-5: detail is never rewritten
        assert body["error"]["message"] == "internal error"
        assert raw not in json.dumps(body["error"])


def test_legitimate_route_detail_survives_while_message_stays_catalog_default():
    for raw in (
        "username must not be blank",
        "panel role required",
        "conversation not found",
        "timezone must be a valid IANA timezone",
        "toggle key is not allowed from the panel",
        "invalid credentials",
        "account locked",
        "technician is inactive",
        "recipient already exists",
        "profile fields cannot be empty",
    ):

        def probe(detail=raw):
            raise HTTPException(status_code=409, detail=detail)

        body = _probe_client(probe).get("/probe").json()
        assert body["detail"] == raw
        assert body["error"]["message"] == "conflict"


def test_domain_error_never_envelopes_protocol_paths():
    app = FastAPI()
    install_error_handlers(app, envelope_paths=("/mcp", "/oauth/token"))

    class _Boom(DomainError):
        code = ErrorCode.INVALID_CASE
        http_status = 400

    def boom():
        raise _Boom("x")

    app.add_api_route("/mcp", boom, methods=["GET"])
    app.add_api_route("/oauth/token", boom, methods=["GET"])

    client = TestClient(app)
    for path in ("/mcp", "/oauth/token"):
        response = client.get(path)
        assert response.status_code == 400
        assert response.json() == {"detail": "x"}


def test_legacy_codes_emitted_by_routes_are_in_the_catalog_with_matching_status():
    from app.errors import ERROR_SPECS
    from app.services import conversations

    values = {code.value.lower(): code for code in ErrorCode}

    missing_retry = [code for code in conversations.RETRY_REASON_DETAILS if code not in values]
    assert missing_retry == []
    for code, status in conversations.RETRY_REASON_HTTP_STATUS.items():
        assert ERROR_SPECS[values[code]].http_status == status, code

    recipient_codes = (
        "invalid_recipient",
        "invalid_category",
        "invalid_name",
        "invalid_channel",
        "invalid_value",
        "invalid_recipients",
        "duplicate_recipient",
    )
    assert [code for code in recipient_codes if code not in values] == []

    # statuses the routes actually send with these codes
    route_status = {
        "invalid_timezone": 400,
        "invalid_local_time": 400,
        "invalid_schedule": 400,
        "invalid_range": 400,
        "unlinked_appointment": 400,
        "empty_profile_field": 400,
        "template_policy_rejected": 409,
        "push_subscription_owned_by_another_user": 409,
        "duplicate_recipient": 422,
    }
    for code, status in route_status.items():
        assert ERROR_SPECS[values[code]].http_status == status, code
