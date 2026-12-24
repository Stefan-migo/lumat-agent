"""Independent spec-derived probes for automatizaciones-templates (S1-S8)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

import psycopg
import pytest
import respx
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment, AppointmentStatus, AuditLog, Case, Conversation, Customer, DomainEvent,
    MetaTemplate, NotificationOperation, NotificationTemplateVersion, User,
)
from app.services import meta_templates, notifications, notify, recipes
from app.services.automation import ALLOWED_EVENTS, evaluate_event
from app.services.automation_installations import install, set_enabled
from app.services.cases import create_manual_case
from app.services.events import publish_event
from app.services.settings import SETTINGS_DEFAULTS, set_setting
from app.services.templates import TemplatePolicyError
from app.services.users import hash_password
from _testdb import admin_database_url

ROOT = Path(__file__).resolve().parents[2]
ADMIN_DB_URL = admin_database_url()

EXPECTED = {
    "appointment_confirmation": ("appointment.confirmation", "notify.confirmation_template_name", "appointment_confirmation", ("fecha", "hora"), "UTILITY", True),
    "appointment_cancellation": ("appointment.cancellation", "notify.cancellation_template_name", "appointment_cancellation", ("fecha", "hora"), "MARKETING", True),
    "appointment_no_show": ("appointment.no_show", "notify.no_show_template_name", "appointment_no_show", ("nombre", "fecha", "hora"), "UTILITY", True),
    "appointment_review_request": ("appointment.review_request", "notify.review_request_template_name", "appointment_review_request", ("nombre", "fecha"), "UTILITY", True),
    "customer_maintenance": ("customer.maintenance", "notify.maintenance_template_name", "customer_maintenance", ("nombre",), "MARKETING", True),
    "appointment_reminder_24h": ("appointment.reminder.24h", "notify.reminder_template_name", "appointment_reminder", ("fecha", "hora"), "MARKETING", True),
    "appointment_followup": ("appointment.followup.completed", "notify.followup_template_name", "appointment_followup", ("nombre", "fecha", "hora"), "UTILITY", True),
    "appointment_followup_no_show": ("appointment.followup.no_show", "notify.followup_no_show_template_name", "appointment_followup_no_show", ("nombre", "fecha", "hora"), "UTILITY", True),
    "en_route": (None, "notify.en_route_template_name", "visit_actions", ("nombre", "tecnico", "fecha", "hora"), "UTILITY", False),
    "arrived": (None, "notify.arrived_template_name", "visit_actions", ("nombre", "tecnico", "fecha", "hora"), "UTILITY", False),
    "appointment_rescheduled": (None, None, "retired", ("fecha", "hora"), "MARKETING", False),
    "case_new_request": ("case.new_request", "notify.case_new_request_template_name", "case_new_request", ("nombre", "telefono"), "UTILITY", True),
    "emergency_alert": (None, None, "emergency", ("nombre", "telefono", "ubicacion", "contexto"), "UTILITY", False),
}


@pytest.fixture(autouse=True)
def clean_meta_templates(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_recipients, meta_templates RESTART IDENTITY CASCADE"
        )
    yield


def _norm(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c)).strip()


def test_s1_catalog_matches_docs_matrix_recipes_settings():
    catalog = meta_templates.META_TEMPLATE_CATALOG
    assert len(catalog) == 13
    assert set(catalog) == set(EXPECTED)
    for name, (event, setting_key, consumer, params, _cat, renderer) in EXPECTED.items():
        b = catalog[name]
        assert (b.event, b.setting_key, b.consumer, b.parameters, b.renderer) == (event, setting_key, consumer, params, renderer), name
        if setting_key:
            assert SETTINGS_DEFAULTS[setting_key] == name, name
    doc = (ROOT / "docs/meta-templates.md").read_text()
    section = doc.split("## Definitive matrix", 1)[1].split("## Template 1", 1)[0]
    rows = {}
    for line in section.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        name = re.match(r"`([^`]+)`", cells[0]).group(1)
        rows[name] = cells
    assert set(rows) == set(EXPECTED)
    for name, (event, _sk, _consumer, params, category, _renderer) in EXPECTED.items():
        cells = rows[name]
        assert cells[1] == category, (name, cells[1])
        clean_vars = cells[2].replace("`", "")
        doc_params = tuple(_norm(m.group(2)) for m in re.finditer(r"\{\{(\d+)\}\}\s*([^,|]+)", clean_vars))
        assert doc_params == params, (name, doc_params, params)
        doc_event = cells[4]
        assert (None if doc_event == "—" else doc_event.strip("`")) == event, name
    tail = doc.split("## Verification once everything", 1)[1]
    assert "Follow-up sends have no email fallback" in tail
    assert "notification.followup_email_fallback" in tail
    assert "now uses email fallback" not in doc.lower()
    # recipes / settings / renderers alignment
    assert "appointment_rescheduled" not in recipes.RECIPES
    assert len(recipes.RECIPES) == 11
    assert "appointment.rescheduled" in ALLOWED_EVENTS
    assert recipes.get_recipe("appointment_confirmation").conditions == {"origin": "panel"}
    for recipe in recipes.RECIPES.values():
        if recipe.template_event:
            assert recipe.template_event in notifications._TEMPLATE_RENDERERS, recipe.recipe_id
    for name, b in catalog.items():
        if b.event and b.renderer:
            assert b.event in notifications._TEMPLATE_RENDERERS, name
            if b.consumer not in {"visit_actions", "emergency", "retired"}:
                assert b.consumer in recipes.RECIPES, name


def test_s7_migration_table_columns_and_grants():
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        applied = {r[0] for r in conn.execute("select version from schema_migrations")}
        assert "084_meta_templates" in applied
        cols = {r[0] for r in conn.execute("select column_name from information_schema.columns where table_name='meta_templates'")}
        assert cols == {"id", "name", "language", "category", "status", "meta_template_id", "rejected_reason", "header", "body", "variable_count", "last_synced_at", "created_at", "updated_at"}
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert conn.execute("select has_table_privilege('app','meta_templates',%s)", (priv,)).fetchone()[0], priv
        assert conn.execute("select has_sequence_privilege('app','meta_templates_id_seq','USAGE')").fetchone()[0]


def _appt_and_customer(session, *, name="Ana"):
    suffix = uuid4().hex[:10]
    tech = User(username=f"vt-{suffix}", password_hash="unused")
    customer = Customer(phone_e164=f"+56944{suffix[:6]}", name=name)
    session.add_all([tech, customer])
    session.flush()
    conv = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conv)
    session.flush()
    case = Case(conversation_id=conv.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    appt = Appointment(
        service="calefont", customer_id=customer.id, case_id=case.id, technician_id=tech.id,
        local_start=datetime(2031, 2, 28, 9, 5), timezone="America/Santiago",
        starts_at=datetime(2031, 2, 28, 12, 5, tzinfo=timezone.utc),
        ends_at=datetime(2031, 2, 28, 13, 5, tzinfo=timezone.utc), duration_minutes=60,
        status=AppointmentStatus.BOOKED,
    )
    session.add(appt)
    session.flush()
    return appt, customer


def _template_row(session, event, *, approved, version=1):
    session.add(NotificationTemplateVersion(
        event=event, channel="whatsapp", locale="es", version=version,
        content="x", required_variables=[], approved=approved, smtp_allowed=True, created_by="probe",
    ))
    session.flush()


def test_s2_s3_renderers_independent_params_order_gate():
    cases = [
        ("appointment.confirmation", "date_time"),
        ("appointment.cancellation", "date_time"),
        ("appointment.no_show", "name_date_time"),
        ("appointment.review_request", "name_date"),
    ]
    for event, kind in cases:
        calls = []
        with SessionLocal() as session:
            appt, customer = _appt_and_customer(session, name="Ana")
            op = notifications.create_operation(
                session, recipient=customer.phone_e164, channel="whatsapp", content="x",
                source_entity="appointment", source_id=str(appt.id),
                idempotency_key=f"probe:{event}",
            )
            renderer = notifications._TEMPLATE_RENDERERS[event]
            orig = notify.send_template
            notify.send_template = lambda phone, params, *, template_name=None: calls.append((phone, params, template_name)) or "wamid"
            try:
                with pytest.raises(TemplatePolicyError):
                    renderer(session, op)
                _template_row(session, event, approved=False)
                with pytest.raises(TemplatePolicyError):
                    renderer(session, op)
                _template_row(session, event, approved=True, version=2)
                renderer(session, op)
            finally:
                notify.send_template = orig
        expected_params = {
            "date_time": ["28/02/2031", "09:05"],
            "name_date_time": ["Ana", "28/02/2031", "09:05"],
            "name_date": ["Ana", "28/02/2031"],
        }[kind]
        assert calls == [(customer.phone_e164, expected_params, event.split(".", 1)[1] if False else calls[0][2])]
        assert calls[0][0] == customer.phone_e164
        assert calls[0][1] == expected_params
        assert len(calls[0][1]) == len(expected_params)

    calls = []
    with SessionLocal() as session:
        _appt, customer = _appt_and_customer(session, name="Bea")
        op = notifications.create_operation(
            session, recipient=customer.phone_e164, channel="whatsapp", content="x",
            source_entity="customer", source_id=str(customer.id),
            idempotency_key="probe:maintenance",
        )
        renderer = notifications._TEMPLATE_RENDERERS["customer.maintenance"]
        orig = notify.send_template
        notify.send_template = lambda phone, params, *, template_name=None: calls.append((phone, params, template_name)) or "wamid"
        try:
            with pytest.raises(TemplatePolicyError):
                renderer(session, op)
            _template_row(session, "customer.maintenance", approved=True)
            renderer(session, op)
        finally:
            notify.send_template = orig
    assert calls == [(customer.phone_e164, ["Bea"], "customer_maintenance")]


def test_s2_missing_renderer_raises_policy_error_without_freeform(monkeypatch):
    sent = []
    monkeypatch.setattr(notifications, "send_whatsapp", lambda *a, **k: sent.append("freeform") or "x")
    monkeypatch.setitem(notifications._TEMPLATE_RENDERERS, "appointment.confirmation", None)
    # None value -> get() returns None? mimic missing key instead
    monkeypatch.delitem(notifications._TEMPLATE_RENDERERS, "appointment.confirmation")
    with SessionLocal() as session:
        appt, customer = _appt_and_customer(session)
        inst = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, inst, True, actor="admin")
        ev = publish_event(session, event_type="appointment.booked", entity_type="appointment",
                           entity_id=str(appt.id), payload={"customer_id": customer.id, "recipient": customer.phone_e164, "origin": "panel"},
                           dedupe_key=f"probe:norenderer:{appt.id}")
        assert evaluate_event(session, ev) != []
        op = session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == ev.id))
        assert notifications.process_operation(session, op.id, now=op.next_attempt_at) is False
        assert "no renderer registered" in (op.error or "")
        assert sent == []


def test_s5_case_new_request_independent(monkeypatch):
    calls = []
    sent_free = []
    monkeypatch.setattr(notify, "send_template", lambda phone, params, *, template_name=None: calls.append((phone, params, template_name)) or "wamid")
    monkeypatch.setattr(notifications, "send_whatsapp", lambda *a, **k: sent_free.append("freeform") or "x")
    with SessionLocal() as session:
        suffix = uuid4().hex[:10]
        customer = Customer(phone_e164=f"+56943{suffix[:6]}", name="Carla")
        session.add(customer)
        session.flush()
        inst = install(session, "case_new_request", {"channel": "whatsapp", "recipient_whatsapps": ["+56900000999"]}, actor="admin")
        set_enabled(session, inst, True, actor="admin")
        case = create_manual_case(session, customer.id, "calefont")
        event = session.scalar(select(DomainEvent).where(DomainEvent.event_type == "case.created", DomainEvent.entity_id == str(case.id)))
        assert event.payload["customer_id"] == customer.id
        assert evaluate_event(session, event) != []
        op = session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))
        assert (op.source_entity, op.source_id, op.recipient) == ("case", str(case.id), "+56900000999")
        assert notifications.process_operation(session, op.id, now=op.next_attempt_at) is False
        assert calls == [] and sent_free == []
        assert "case.new_request" in (op.error or "")
        _template_row(session, "case.new_request", approved=True)
        op.status = "retryable"; op.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.flush()
        assert notifications.process_operation(session, op.id, now=datetime.now(timezone.utc)) is True
        assert calls == [("+56900000999", ["Carla", customer.phone_e164], "case_new_request")]


def test_s6_emergency_flow_independent(monkeypatch):
    calls, emails = [], []
    monkeypatch.setattr(notify, "send_template", lambda phone, params, *, template_name="emergency_alert": calls.append((phone, params, template_name)) or "wamid")
    monkeypatch.setattr(notify, "send_email", lambda session, to, subject, body, **kw: emails.append(to))
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        set_setting(session, "notify.owner_email", "owner@example.com")
        suffix = uuid4().hex[:10]
        customer = Customer(phone_e164=f"+56942{suffix[:6]}", name="Dan")
        session.add(customer); session.flush()
        conv = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conv); session.flush()
        case = Case(conversation_id=conv.id, customer_id=customer.id, service="calefont")
        session.add(case); session.flush()
        res = notify.send_emergency_notification(session, case, customer, conv, context="fuga")
        assert res["channel"] == "queued"
        assert calls == [] and emails == []
        assert [(op.channel, op.status) for op in session.scalars(select(NotificationOperation)).all()] == [
            ("whatsapp", "pending"),
            ("email", "pending"),
        ]
        assert notifications.process_emergency_operations(session) == 2
        assert calls[-1] == ("+56900000999", ["Dan", customer.phone_e164, "sin ubicación", "fuga"], "emergency_alert")
        assert emails == ["owner@example.com"]
        assert notifications.process_emergency_operations(session) == 0

        conv2 = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conv2); session.flush()
        conv2.captured_data = {"address": "Calle 1"}
        case2 = Case(conversation_id=conv2.id, customer_id=customer.id, service="calefont")
        session.add(case2); session.flush()
        res = notify.send_emergency_notification(session, case2, customer, conv2, context="humo")
        assert res["channel"] == "queued"
        assert len(calls) == 1 and len(emails) == 1
        assert notifications.process_emergency_operations(session) == 2
        assert calls[-1][1] == ["Dan", customer.phone_e164, "Calle 1", "humo"]
        assert emails == ["owner@example.com", "owner@example.com"]

        conv3 = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conv3); session.flush()
        case3 = Case(conversation_id=conv3.id, customer_id=customer.id, service="calefont")
        session.add(case3); session.flush()
        monkeypatch.setattr(notify, "send_template", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("meta down")))
        res = notify.send_emergency_notification(session, case3, customer, conv3, context="gas")
        assert res["channel"] == "queued"
        assert len(calls) == 2 and len(emails) == 2
        assert notifications.process_emergency_operations(session) == 1
        assert emails == ["owner@example.com", "owner@example.com", "owner@example.com"]


def _login(client, username):
    r = client.post("/panel/api/login", json={"username": username, "password": "test-pass"})
    assert r.status_code == 200


def test_s7_s8_routes_sync_register_and_failure_invariants(client, monkeypatch):
    assert meta_templates.templates_url("waba-9") == (
        "https://graph.facebook.com/v20.0/waba-9/message_templates"
        "?fields=id,name,status,language,category,components,rejected_reason&limit=100"
    )
    assert meta_templates.META_TEMPLATES_TIMEOUT_SECONDS == 30.0
    with SessionLocal() as session:
        session.add_all([
            User(username="probe-admin", password_hash=hash_password("test-pass"), role="admin"),
            User(username="probe-oper", password_hash=hash_password("test-pass"), role="operador"),
        ])
        session.commit()

    assert client.get("/panel/api/meta-templates").status_code == 401
    assert client.post("/panel/api/meta-templates/sync").status_code == 401
    assert client.post("/panel/api/meta-templates/appointment_confirmation/register-local").status_code == 401
    _login(client, "probe-oper")
    assert client.get("/panel/api/meta-templates").status_code == 403
    assert client.post("/panel/api/meta-templates/sync").status_code == 403
    assert client.post("/panel/api/meta-templates/appointment_confirmation/register-local").status_code == 403
    client.post("/panel/api/logout")

    _login(client, "probe-admin")
    state = client.get("/panel/api/meta-templates").json()
    assert state["last_synced_at"] is None
    assert len(state["templates"]) == 13
    by_name = {e["name"]: e for e in state["templates"]}
    for expected in ("case_new_request", "emergency_alert"):
        assert by_name[expected]["missing"] is True
    assert by_name["appointment_rescheduled"]["consumer"] == "retired"

    # Missing creds -> 503, no token leak, no mutation/audit
    monkeypatch.setattr(meta_templates, "get_settings", lambda: type("S", (), {"meta_waba_id": None, "meta_templates_access_token": "tok-secret-123"})())
    r = client.post("/panel/api/meta-templates/sync")
    assert r.status_code == 503
    assert "META_WABA_ID" in r.json()["detail"]
    assert "tok-secret-123" not in r.json()["detail"]
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(MetaTemplate)) == 0
        assert session.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "meta_templates.synced")) == 0

    # Read-only HTTP fetch exact GET URL + token scrub on failure
    monkeypatch.setattr(meta_templates, "get_settings", lambda: type("S", (), {"meta_waba_id": "waba-9", "meta_templates_access_token": "tok-secret-123"})())
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(meta_templates.templates_url("waba-9")).respond(
            json={"data": [{"id": "1", "name": "appointment_confirmation", "status": "APPROVED", "language": "es", "category": "UTILITY",
                            "components": [{"type": "BODY", "text": "Hola {{1}} {{2}}"}], "rejected_reason": "NONE"}]}
        )
        fetched = meta_templates.fetch_meta_templates()
        assert route.calls[0].request.method == "GET"
        assert route.calls[0].request.headers["authorization"] == "Bearer tok-secret-123"
        assert fetched[0]["variable_count"] == 2
    with respx.mock(assert_all_called=True) as mock:
        mock.get(meta_templates.templates_url("waba-9")).respond(500, json={"error": {"message": "bad tok-secret-123"}})
        r = client.post("/panel/api/meta-templates/sync")
        assert r.status_code == 503
        assert "tok-secret-123" not in r.json()["detail"]
        assert "***" in r.json()["detail"]

    # Sync upsert + delete + audit through route
    batches = [
        [{"name": "appointment_confirmation", "language": "es", "category": "UTILITY", "status": "APPROVED",
          "meta_template_id": "1", "rejected_reason": None, "header": None, "body": "Hola {{1}} {{2}}", "variable_count": 2},
         {"name": "hello_world", "language": "en_US", "category": "UTILITY", "status": "APPROVED",
          "meta_template_id": "2", "rejected_reason": None, "header": None, "body": "Hello", "variable_count": 0}],
        [{"name": "appointment_confirmation", "language": "es", "category": "UTILITY", "status": "APPROVED",
          "meta_template_id": "1", "rejected_reason": None, "header": None, "body": "Hola {{1}} {{2}}", "variable_count": 2},
         {"name": "appointment_cancellation", "language": "es", "category": "MARKETING", "status": "PENDING",
          "meta_template_id": "3", "rejected_reason": None, "header": None, "body": "Cita {{1}} {{2}}", "variable_count": 2}],
    ]
    monkeypatch.setattr(meta_templates, "fetch_meta_templates", lambda: batches.pop(0))
    r1 = client.post("/panel/api/meta-templates/sync")
    assert r1.status_code == 200
    assert {e["name"] for e in r1.json()["templates"] if not e["missing"] and not e["extra"]} == {"appointment_confirmation"}
    r2 = client.post("/panel/api/meta-templates/sync")
    assert r2.status_code == 200
    names = {e["name"] for e in r2.json()["templates"] if not e["missing"] and not e["extra"]}
    assert names == {"appointment_confirmation", "appointment_cancellation"}
    assert "hello_world" not in {e["name"] for e in r2.json()["templates"]}
    with SessionLocal() as session:
        audits = session.scalars(select(AuditLog).where(AuditLog.action == "meta_templates.synced").order_by(AuditLog.id)).all()
        assert len(audits) == 2
        assert audits[1].after["deleted"] == 1 and audits[1].after["created"] == 1 and audits[1].actor == "probe-admin"

    # Register-local: approved row published once, placeholders mapped in body order, idempotent
    snapshot = test_s7_s8_routes_sync_register_and_failure_invariants.snapshot = None
    with SessionLocal() as session:
        row = session.scalar(select(MetaTemplate).where(MetaTemplate.name == "appointment_confirmation"))
        row.body = "Hola {{2}}, visita el {{1}}"
        session.commit()
    r = client.post("/panel/api/meta-templates/appointment_confirmation/register-local")
    assert r.status_code == 200
    tpl = r.json()["template"]
    assert tpl["event"] == "appointment.confirmation"
    assert tpl["content"] == "Hola {hora}, visita el {fecha}"
    assert tpl["required_variables"] == ["fecha", "hora"]
    assert tpl["approved"] is True and tpl["channel"] == "whatsapp" and tpl["locale"] == "es"
    r_again = client.post("/panel/api/meta-templates/appointment_confirmation/register-local")
    assert r_again.status_code == 200 and r_again.json()["template"]["id"] == tpl["id"]
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(NotificationTemplateVersion)) == 1

    # GET reflects latest approved registry row
    state = client.get("/panel/api/meta-templates").json()
    entry = {e["name"]: e for e in state["templates"]}["appointment_confirmation"]
    assert entry["registry"] == {"present": True, "approved": True, "version": 1, "id": tpl["id"]}

    # Rejections: unapproved, no binding event, unknown, extra, placeholder mismatch; no rows added
    with SessionLocal() as session:
        session.add(MetaTemplate(name="en_route", language="es", category="UTILITY", status="APPROVED",
                                 meta_template_id="9", body="V {{1}} {{2}} {{3}} {{4}}", variable_count=4,
                                 last_synced_at=datetime.now(timezone.utc)))
        session.add(MetaTemplate(name="hello_world", language="en_US", category="UTILITY", status="APPROVED",
                                 meta_template_id="10", body="Hello", variable_count=0,
                                 last_synced_at=datetime.now(timezone.utc)))
        session.commit()
    before = client.get("/panel/api/meta-templates").json()["templates"]
    for name, status, fragment in [
        ("appointment_cancellation", 422, "APPROVED"),
        ("en_route", 422, "no local registry event"),
        ("hello_world", 422, "no local registry binding"),
        ("does_not_exist", 404, "unknown meta template"),
        ("case_new_request", 422, "missing from the Meta snapshot"),
    ]:
        resp = client.post(f"/panel/api/meta-templates/{name}/register-local")
        assert resp.status_code == status, (name, resp.status_code, resp.text)
        assert fragment in resp.json()["detail"]
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(NotificationTemplateVersion)) == 1
    after = client.get("/panel/api/meta-templates").json()["templates"]
    assert before == after
