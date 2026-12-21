"""F2 T7 / L13(a) — durable emergency alert notification contracts (unit).

DB-free contracts for the pure pieces of the emergency-alert outbox
(NotificationOperation reuse, no new infrastructure):
- deterministic operation identity (`case:{case_id}:emergency`)
- operation recognition for the process/sweep dispatch
- template parameter composition and content encode/decode (legacy pipe rows)
- unknown delivery outcome classification
"""

import smtplib

from types import SimpleNamespace

import httpx
import pytest

from app.services import notify


# ---------------------------------------------------------------------------
# Deterministic operation identity
# ---------------------------------------------------------------------------


def test_emergency_operation_key_is_deterministic_and_case_scoped():
    assert notify.emergency_operation_key(7) == "case:7:emergency"
    assert notify.emergency_operation_key(7) == notify.emergency_operation_key("7")
    # Distinct cases (distinct emergency identities) never share an operation.
    assert notify.emergency_operation_key(7) != notify.emergency_operation_key(8)


def test_is_emergency_operation_matches_only_the_case_emergency_operation():
    emergency = SimpleNamespace(
        channel="whatsapp",
        source_entity="case",
        source_id="7",
        idempotency_key="case:7:emergency",
    )
    assert notify.is_emergency_operation(emergency) is True

    # Wrong source_id vs key mismatch is not an emergency operation.
    assert notify.is_emergency_operation(
        SimpleNamespace(
            channel="whatsapp",
            source_entity="case",
            source_id="8",
            idempotency_key="case:7:emergency",
        )
    ) is False
    # Other channels / entities / ordinary case notifications are untouched.
    assert notify.is_emergency_operation(
        SimpleNamespace(
            channel="email",
            source_entity="case",
            source_id="7",
            idempotency_key="case:7:emergency",
        )
    ) is False
    assert notify.is_emergency_operation(
        SimpleNamespace(
            channel="whatsapp",
            source_entity="case",
            source_id="7",
            idempotency_key="case:7:new_request",
        )
    ) is False
    assert notify.is_emergency_operation(
        SimpleNamespace(
            channel="panel",
            source_entity="conversation",
            source_id="7",
            idempotency_key="panel:emergencia:7",
        )
    ) is False


# ---------------------------------------------------------------------------
# Template params and durable content
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, captured, expected_location",
    [
        ("Ana", {}, "sin ubicación"),
        (None, {}, "sin ubicación"),
        ("   ", {"comuna": "Providencia"}, "Providencia"),
        ("Ana", {"address": "Av. Siempre Viva 123", "comuna": "Providencia"}, "Av. Siempre Viva 123"),
    ],
)
def test_emergency_params_fixed_four_positional_shape(name, captured, expected_location):
    customer = SimpleNamespace(name=name, phone_e164="+56945123456")
    conversation = SimpleNamespace(captured_data=captured)
    params = notify.emergency_params(customer, conversation, "fuga de gas")
    assert params == [
        notify.customer_display_name(customer),
        "+56945123456",
        expected_location,
        "fuga de gas",
    ]
    assert all(isinstance(param, str) and param.strip() for param in params)


def test_emergency_content_round_trips_params_including_pipe_characters():
    params = ["Ana", "+56945123456", "Calle 1 | Depto 2", "fuga de gas | olor fuerte"]
    content = notify.emergency_content(params)
    assert notify.emergency_params_from_content(content) == params


def test_emergency_params_from_content_parses_legacy_pipe_rows():
    legacy = "Ana|+56945123456|sin ubicación|fuga de gas | en la cocina"
    assert notify.emergency_params_from_content(legacy) == [
        "Ana",
        "+56945123456",
        "sin ubicación",
        "fuga de gas | en la cocina",
    ]
    # Malformed short legacy content pads to the four positional params.
    assert notify.emergency_params_from_content("Ana|+56945123456") == [
        "Ana",
        "+56945123456",
        "",
        "",
    ]


# ---------------------------------------------------------------------------
# Unknown delivery outcome classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error, expected",
    [
        (httpx.ReadTimeout("timed out"), True),
        (httpx.RemoteProtocolError("peer closed connection"), True),
        (httpx.ConnectTimeout("connect timed out"), False),
        (httpx.ConnectError("connection reset"), False),
        (httpx.PoolTimeout("pool timed out"), False),
        (httpx.ProxyError("proxy failed"), False),
        (httpx.UnsupportedProtocol("unsupported protocol"), False),
        (TimeoutError("smtp timeout"), True),
        (
            httpx.HTTPStatusError(
                "400 invalid",
                request=httpx.Request("POST", "https://graph.facebook.com/v20.0/1/messages"),
                response=httpx.Response(400),
            ),
            False,
        ),
        (RuntimeError("meta rejected template"), False),
        (RuntimeError("delivery outcome unknown after reset"), True),
    ],
)
def test_outcome_is_unknown_distinguishes_timeouts_from_definitive_errors(error, expected):
    assert notify.outcome_is_unknown(error) is expected


def test_emergency_alert_delivery_error_carries_outcome_flag():
    definitive = notify.EmergencyAlertDeliveryError("both channels failed")
    assert definitive.outcome_unknown is False
    unknown = notify.EmergencyAlertDeliveryError("timed out", outcome_unknown=True)
    assert unknown.outcome_unknown is True
    assert "timed out" in str(unknown)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (smtplib.SMTPServerDisconnected("connection closed after DATA"), True),
        (ConnectionResetError("reset after body sent"), True),
        (TimeoutError("smtp read timed out"), True),
        (smtplib.SMTPRecipientsRefused({"owner@example.com": (550, b"no such user")}), False),
        (smtplib.SMTPDataError(554, b"rejected"), False),
        (smtplib.SMTPAuthenticationError(535, b"bad credentials"), False),
        (smtplib.SMTPConnectError(421, b"service unavailable"), False),
        (ConnectionRefusedError("connection refused before send"), False),
        (OSError("SMTP connection refused"), False),
    ],
)
def test_outcome_is_unknown_classifies_smtp_disconnection_as_ambiguous(error, expected):
    assert notify.outcome_is_unknown(error) is expected


def _smtp_config(**overrides):
    config = SimpleNamespace(
        host="smtp.example.test",
        port=25,
        from_address="owner@example.test",
        user="",
        password=None,
        tls="none",
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


class _BaseFakeSMTP:
    def __init__(self, host, port):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def sendmail(self, from_addr, to_addrs, msg):
        raise AssertionError("sendmail should not be reached")


def test_send_email_connect_phase_disconnect_is_definitively_not_sent(monkeypatch):
    monkeypatch.setattr(
        "app.services.smtp.load_smtp_config", lambda session: _smtp_config()
    )

    class _DisconnectingSMTP(_BaseFakeSMTP):
        def __init__(self, host, port):
            raise smtplib.SMTPServerDisconnected("connection closed during greeting")

    monkeypatch.setattr(notify.smtplib, "SMTP", _DisconnectingSMTP)

    with pytest.raises(smtplib.SMTPServerDisconnected) as excinfo:
        notify.send_email(None, "owner@example.test", "Asunto", "Cuerpo")

    assert excinfo.value.outcome_unknown is False
    assert notify.outcome_is_unknown(excinfo.value) is False


@pytest.mark.parametrize(
    ("phase", "config_overrides"),
    [
        ("starttls", {"tls": "starttls"}),
        ("login", {"user": "smtp-user", "password": "smtp-pass"}),
    ],
)
def test_send_email_pre_body_phase_failure_is_definitively_not_sent(
    monkeypatch, phase, config_overrides
):
    monkeypatch.setattr(
        "app.services.smtp.load_smtp_config",
        lambda session: _smtp_config(**config_overrides),
    )

    class _FailingSMTP(_BaseFakeSMTP):
        def starttls(self):
            if phase == "starttls":
                raise smtplib.SMTPServerDisconnected(
                    "connection closed during STARTTLS"
                )

        def login(self, user, password):
            if phase == "login":
                raise smtplib.SMTPServerDisconnected("connection closed during LOGIN")

    monkeypatch.setattr(notify.smtplib, "SMTP", _FailingSMTP)

    with pytest.raises(smtplib.SMTPServerDisconnected) as excinfo:
        notify.send_email(None, "owner@example.test", "Asunto", "Cuerpo")

    assert excinfo.value.outcome_unknown is False
    assert notify.outcome_is_unknown(excinfo.value) is False


def test_send_email_sendmail_disconnect_stays_ambiguous(monkeypatch):
    monkeypatch.setattr(
        "app.services.smtp.load_smtp_config", lambda session: _smtp_config()
    )

    class _DisconnectingSMTP(_BaseFakeSMTP):
        def sendmail(self, from_addr, to_addrs, msg):
            raise smtplib.SMTPServerDisconnected("connection closed after DATA")

    monkeypatch.setattr(notify.smtplib, "SMTP", _DisconnectingSMTP)

    with pytest.raises(smtplib.SMTPServerDisconnected) as excinfo:
        notify.send_email(None, "owner@example.test", "Asunto", "Cuerpo")

    assert not hasattr(excinfo.value, "outcome_unknown")
    assert notify.outcome_is_unknown(excinfo.value) is True
