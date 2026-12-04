"""Inbound media is stored with its metadata and served by an authenticated endpoint.

The endpoint must serve the stored bytes for the owning conversation and refuse a
missing file, another conversation's message, and a stored path outside the media
directory (a path-traversal attempt in the database must never leak a file).
"""

from types import SimpleNamespace

import httpx
import respx
from sqlalchemy import select

from app.config import get_settings

from app.db import SessionLocal
from app.models import Conversation, Customer, Message, MessageDirection, MessageStatus, MessageType
from app.webhook import ingest


def _login(client):
    from app.models import User, UserRole
    from app.services.users import hash_password
    with SessionLocal() as session:
        session.add(User(username="oper", password_hash=hash_password("oper-pass"), role=UserRole.OPERADOR, active=True))
        session.commit()
    assert client.post("/panel/api/login", json={"username": "oper", "password": "oper-pass"}).status_code == 200


def _seed_media_message():
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977776666")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        message = Message(wamid="wamid.endpoint", conversation_id=conversation.id,
                          direction=MessageDirection.INBOUND, msg_type=MessageType.IMAGE,
                          media_url="https://lookaside.example/photo", caption="Here is the photo", status=MessageStatus.RECEIVED)
        session.add(message)
        session.commit()
        return conversation.id, message.id


def test_location_messages_expose_valid_pin_payload_only(client, migrated_db):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977776666")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        valid = Message(
            wamid="wamid.location.valid",
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.LOCATION,
            payload={"type": "location", "location": {
                "latitude": -33.4489, "longitude": -70.6693,
                "name": "Plaza de Armas", "address": "Santiago", "url": "https://maps.example/pin",
            }},
            status=MessageStatus.RECEIVED,
        )
        invalid = Message(
            wamid="wamid.location.invalid",
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.LOCATION,
            payload={"type": "location", "location": {"latitude": -33.4489}},
            status=MessageStatus.RECEIVED,
        )
        session.add_all([valid, invalid])
        session.commit()
        conversation_id = conversation.id
        valid_id, invalid_id = valid.id, invalid.id

    _login(client)
    response = client.get(f"/panel/api/conversations/{conversation_id}")
    assert response.status_code == 200
    messages = {item["id"]: item for item in response.json()["messages"]}
    assert messages[valid_id]["location"] == {
        "latitude": -33.4489,
        "longitude": -70.6693,
        "name": "Plaza de Armas",
        "address": "Santiago",
        "url": "https://maps.example/pin",
    }
    assert "location" not in messages[invalid_id]


def test_invalid_pin_coordinates_are_never_exposed(client, migrated_db):
    invalid_locations = [
        {"latitude": True, "longitude": -70.66},
        {"latitude": 91, "longitude": -70.66},
        {"latitude": -33.45, "longitude": 181},
        {"latitude": "nan", "longitude": -70.66},
        {"latitude": -33.45},
    ]
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977776666")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        for index, location in enumerate(invalid_locations):
            session.add(Message(
                wamid=f"wamid.location.invalid.{index}", conversation_id=conversation.id,
                direction=MessageDirection.INBOUND, msg_type=MessageType.LOCATION,
                payload={"type": "location", "location": location},
                status=MessageStatus.RECEIVED,
            ))
        session.commit()
        conversation_id = conversation.id

    _login(client)
    response = client.get(f"/panel/api/conversations/{conversation_id}")
    assert response.status_code == 200
    assert len(response.json()["messages"]) == len(invalid_locations)
    assert all("location" not in item for item in response.json()["messages"])


def test_downloaded_media_is_stored_and_served_inline(
    client, monkeypatch, tmp_path, migrated_db, mock_openai_chat, mock_meta_send
):
    conversation_id, message_id = _seed_media_message()
    # Both sides must agree on the directory: ingest writes the file and the route
    # serves it only when the stored path resolves inside `settings.media_dir`.
    monkeypatch.setattr(ingest, "get_settings", lambda: SimpleNamespace(
        media_dir=get_settings().media_dir, meta_access_token="test-token",
        burst_idle_seconds=0.0,
    ))
    with respx.mock:
        respx.get("https://lookaside.example/photo").mock(
            return_value=httpx.Response(200, content=b"photo-bytes", headers={"content-type": "image/jpeg; charset=binary"})
        )
        ingest.sweep_received()
    _login(client)
    response = client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media")
    assert response.status_code == 200
    assert response.content == b"photo-bytes"
    assert response.headers["content-type"] == "image/jpeg"
    assert "inline" in response.headers["content-disposition"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"
    thread = client.get(f"/panel/api/conversations/{conversation_id}").json()
    item = next(row for row in thread["messages"] if row["id"] == message_id)
    assert item["media_available"] is True
    assert item["caption"] == "Here is the photo"
    assert item["media_download_url"].endswith(f"/{message_id}/media")


def test_media_endpoint_rejects_wrong_conversation_missing_and_outside_path(
    client, monkeypatch, tmp_path, migrated_db
):
    conversation_id, message_id = _seed_media_message()
    outside = tmp_path.parent / "secret.bin"
    outside.write_bytes(b"do-not-serve")
    _login(client)
    assert client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media").status_code == 404
    with SessionLocal() as session:
        customer_id = session.scalar(select(Customer.id).where(Customer.phone_e164 == "+56977776666"))
        other = Conversation(customer_id=customer_id, wa_phone="+56977776666")
        session.add(other)
        session.commit()
        other_id = other.id
    assert client.get(f"/panel/api/conversations/{other_id}/messages/{message_id}/media").status_code == 404
    monkeypatch.setattr(
        "app.panel.api.routes.conversations.get_settings",
        lambda: SimpleNamespace(media_dir=str(tmp_path)),
    )
    with SessionLocal() as session:
        row = session.get(Message, message_id)
        row.stored_path = str(outside)
        session.commit()
    assert client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media").status_code == 404


def test_media_endpoint_is_forbidden_to_technician(client, migrated_db):
    from app.models import User, UserRole
    from app.services.users import hash_password
    with SessionLocal() as session:
        session.add(User(username="media-tech", password_hash=hash_password("tech-pass"), role=UserRole.TECNICO, active=True))
        session.commit()
    assert client.post("/panel/api/login", json={"username": "media-tech", "password": "tech-pass"}).status_code == 200
    conversation_id, message_id = _seed_media_message()
    response = client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media")
    assert response.status_code == 403


def test_media_endpoint_serves_only_real_files_inside_media_dir_and_requires_auth(
    client, monkeypatch, tmp_path, migrated_db
):
    conversation_id, message_id = _seed_media_message()
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    real_file = media_dir / "real.jpg"
    real_file.write_bytes(b"safe")
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"secret")
    link = media_dir / "link.jpg"
    link.symlink_to(outside)
    monkeypatch.setattr(
        "app.panel.api.routes.conversations.get_settings",
        lambda: SimpleNamespace(media_dir=str(media_dir)),
    )
    with SessionLocal() as session:
        row = session.get(Message, message_id)
        row.stored_path = str(link)
        row.content_type = "image/jpeg"
        session.commit()
    assert client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media").status_code == 401
    _login(client)
    assert client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media").status_code == 404
    with SessionLocal() as session:
        session.get(Message, message_id).stored_path = str(real_file)
        session.commit()
    response = client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media")
    assert response.status_code == 200
    assert response.content == b"safe"


def test_media_endpoint_rejects_active_and_unknown_inline_types(client, monkeypatch, tmp_path, migrated_db):
    conversation_id, message_id = _seed_media_message()
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    media_file = media_dir / "payload.bin"
    media_file.write_bytes(b"active-content")
    monkeypatch.setattr(
        "app.panel.api.routes.conversations.get_settings",
        lambda: SimpleNamespace(media_dir=str(media_dir)),
    )
    _login(client)
    for content_type in ("image/svg+xml", "application/x-unknown"):
        with SessionLocal() as session:
            row = session.get(Message, message_id)
            row.stored_path = str(media_file)
            row.content_type = content_type
            session.commit()
        response = client.get(f"/panel/api/conversations/{conversation_id}/messages/{message_id}/media")
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        assert "inline" not in response.headers["content-disposition"]
