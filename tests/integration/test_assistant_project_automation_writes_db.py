"""Precomputed project-create embeddings stay outside the service's embed call (R4-001)."""

from uuid import uuid4

import pytest

from app.db import SessionLocal
from app.models import User, UserRole
from app.services import projects


def test_projects_create_uses_precomputed_embedding_without_embedding(migrated_db, monkeypatch):
    def fail(_texts):
        pytest.fail("projects.create must not embed when purpose_embedding is supplied")

    monkeypatch.setattr(projects.kb, "embed_texts", fail)
    with SessionLocal() as session:
        owner = User(
            username=f"precomputed-{uuid4().hex[:8]}",
            password_hash="unused",
            role=UserRole.ADMIN,
        )
        session.add(owner)
        session.flush()
        created = projects.create(
            session, f"precomputed-{uuid4().hex[:8]}", "Precomputed",
            "purpose without embedding", owner_id=owner.id,
            purpose_embedding=[0.5] + [0.0] * 383,
        )
        session.flush()
        assert created.purpose_embedding is not None
