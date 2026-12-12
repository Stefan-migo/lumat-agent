"""Every user owns one General folder: created once, owner-scoped, no inherited ceiling."""

from uuid import uuid4

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import InternalChatThread, Project, User
from app.services import projects
from app.services.project_config import resolve_effective_config
from app.services.users import hash_password


def _user(session, role="operador") -> User:
    user = User(username=f"general-{uuid4().hex[:10]}", password_hash=hash_password("pass"), role=role)
    session.add(user)
    session.flush()
    return user


def test_ensure_general_creates_one_folder_per_user():
    with SessionLocal() as session:
        user = _user(session)
        first = projects.ensure_general(session, user.id)
        second = projects.ensure_general(session, user.id)
        session.flush()
        count = session.scalar(
            select(func.count()).select_from(Project).where(
                Project.owner_id == user.id, Project.slug == projects.GENERAL_SLUG
            )
        )

    assert first.id == second.id
    assert count == 1
    assert (first.slug, first.name) == (projects.GENERAL_SLUG, projects.GENERAL_NAME)


def test_general_is_owner_scoped_and_resolves_to_its_owner_row():
    with SessionLocal() as session:
        owner, other = _user(session), _user(session)
        general = projects.ensure_general(session, owner.id)
        other_general = projects.ensure_general(session, other.id)
        session.flush()
        thread = InternalChatThread(user_id=owner.id, proyecto=projects.GENERAL_SLUG)
        session.add(thread)
        session.flush()

        effective = resolve_effective_config(session, thread, "operador")

    assert general.id != other_general.id
    assert effective.project_id == general.id
    assert effective.instructions == ""


def test_general_carries_no_inherited_ceiling_and_matches_a_sibling_project():
    with SessionLocal() as session:
        user = _user(session)
        general = projects.ensure_general(session, user.id)
        sibling = Project(
            owner_id=user.id, slug=f"sibling-{uuid4().hex[:6]}", name="Sibling",
            purpose="Sibling folder", purpose_embedding=[0.0] * 384,
        )
        session.add(sibling)
        session.flush()
        threads = {
            slug: InternalChatThread(user_id=user.id, proyecto=slug)
            for slug in (projects.GENERAL_SLUG, sibling.slug)
        }
        session.add_all(threads.values())
        session.flush()

        resolved = {
            slug: resolve_effective_config(session, thread, "operador")
            for slug, thread in threads.items()
        }

    # S3: same user, same role, different project -> identical agent configuration.
    assert resolved[projects.GENERAL_SLUG].tools_whitelist == resolved[sibling.slug].tools_whitelist
    assert resolved[projects.GENERAL_SLUG].skills_index == resolved[sibling.slug].skills_index
    assert resolved[projects.GENERAL_SLUG].project_id == general.id


def test_general_is_not_a_purpose_namespace_for_project_deduplication():
    with SessionLocal() as session:
        user = _user(session)
        general = projects.ensure_general(session, user.id)
        session.flush()

        created = projects.create(
            session, "customers-folder", "Customers", projects.GENERAL_PURPOSE, owner_id=user.id
        )
        session.flush()

    assert isinstance(created, Project)
    assert created.id != general.id
