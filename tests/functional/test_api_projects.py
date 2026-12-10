"""Owner-scoped project browse and creation contract (PNL-APP-27)."""

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import InternalChatThread, Project, ProjectAudit, ProjectFile, ProjectFolder


def _login(client, make_user, *, role="operador", username="projects-operator", create=True):
    if create:
        make_user(username, "projects-pass", role=role)
    response = client.post("/panel/api/login", json={"username": username, "password": "projects-pass"})
    assert response.status_code == 200


def _seed_project(owner_id=None, slug="browse-contract"):
    with SessionLocal() as session:
        project = Project(slug=slug, name="Browse Contract", purpose=f"Read-only browse {owner_id} {slug}", purpose_embedding=[0.0] * 384, owner_id=owner_id)
        session.add(project)
        session.commit()
        return project.slug


def test_projects_list_and_detail_are_operator_only(client, make_user):
    user_id = make_user("projects-operator", "projects-pass")
    slug = _seed_project(user_id)
    assert client.get("/panel/api/projects").status_code == 401
    client.post("/panel/api/login", json={"username": "projects-operator", "password": "projects-pass"})

    listing = client.get("/panel/api/projects")
    assert listing.status_code == 200
    assert any(item["slug"] == slug and item["name"] == "Browse Contract" for item in listing.json()["projects"])

    detail = client.get(f"/panel/api/projects/{slug}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["project"]["slug"] == slug
    assert set(body) == {"project"}


def test_projects_detail_missing_and_mutation_routes(client, make_user):
    _login(client, make_user)
    assert client.get("/panel/api/projects/does-not-exist").status_code == 404
    response = client.post("/panel/api/projects", json={})
    assert response.status_code == 422
    # The registry owns rename and delete now, so both routes exist: an empty body is a shape
    # error and an unknown slug is a miss, and neither reaches another owner's project.
    assert client.patch("/panel/api/projects/does-not-exist", json={}).status_code == 422
    assert client.patch("/panel/api/projects/does-not-exist", json={"name": "Renamed"}).status_code == 404
    assert client.delete("/panel/api/projects/does-not-exist").status_code == 404


def test_projects_browse_allows_tecnico(client, make_user):
    make_user("projects-tech", "projects-pass", role="tecnico")
    response = client.post("/panel/api/login", json={"username": "projects-tech", "password": "projects-pass"})
    assert response.status_code == 200
    assert client.get("/panel/api/projects").status_code == 200


def test_tecnico_can_create_own_project(client, make_user):
    owner_id = make_user("projects-tech-create", "projects-pass", role="tecnico")
    client.post("/panel/api/login", json={"username": "projects-tech-create", "password": "projects-pass"})
    created = client.post("/panel/api/projects", json={
        "slug": "tech-private", "name": "Technician Project", "purpose": "Technician-only working namespace",
    })
    assert created.status_code == 201
    with SessionLocal() as session:
        assert session.scalar(select(Project).where(Project.slug == "tech-private")).owner_id == owner_id


def test_project_reads_are_scoped_and_admin_has_no_override(client, make_user):
    owner_a = make_user("owner-a", "projects-pass")
    owner_b = make_user("owner-b", "projects-pass")
    _seed_project(owner_a, "shared")
    _seed_project(owner_b, "shared")
    _login(client, make_user, username="owner-a", create=False)
    # The owner always has a General folder; the other owner's project stays invisible.
    assert [p["slug"] for p in client.get("/panel/api/projects").json()["projects"]] == ["general", "shared"]
    detail = client.get("/panel/api/projects/shared")
    assert detail.status_code == 200
    assert detail.json()["project"]["slug"] == "shared"
    client.post("/panel/api/logout")
    _login(client, make_user, role="admin", username="owner-admin")
    assert [p["slug"] for p in client.get("/panel/api/projects").json()["projects"]] == ["general"]
    assert client.get("/panel/api/projects/shared").status_code == 404


def test_project_creation_is_owned_and_ambiguous_purpose_conflicts(client, make_user):
    owner = make_user("creator", "projects-pass")
    _login(client, make_user, username="creator", create=False)
    first = client.post("/panel/api/projects", json={"slug": "created", "name": "Created", "purpose": "A unique project purpose"})
    assert first.status_code == 201
    with SessionLocal() as session:
        row = session.scalar(select(Project).where(Project.slug == "created"))
        assert row.owner_id == owner
    assert [p["slug"] for p in client.get("/panel/api/projects").json()["projects"]] == ["created", "general"]
    duplicate = client.post("/panel/api/projects", json={"slug": "other", "name": "Other", "purpose": "A unique project purpose"})
    assert duplicate.status_code == 409
    assert duplicate.json()["candidates"][0]["slug"] == "created"
    with SessionLocal() as session:
        assert session.scalar(select(Project).where(Project.slug == "other")) is None
    assert client.post("/panel/api/projects", json={"slug": "x" * 101, "name": "X", "purpose": "valid"}).status_code == 422


def test_project_creation_rejects_a_duplicate_slug(client, make_user):
    make_user("slug-owner", "projects-pass")
    _login(client, make_user, username="slug-owner", create=False)
    first = client.post(
        "/panel/api/projects",
        json={"slug": "invoice-hub", "name": "Invoice Hub", "purpose": "Invoice reconciliation workflow"},
    )
    assert first.status_code == 201
    again = client.post(
        "/panel/api/projects",
        json={"slug": "Invoice Hub", "name": "Invoice Hub Copy", "purpose": "Espresso machine maintenance log"},
    )
    assert again.status_code == 409
    with SessionLocal() as session:
        rows = session.scalars(select(Project).where(Project.slug == "invoice-hub")).all()
        assert [row.name for row in rows] == ["Invoice Hub"]


def _seed_stored_config(owner_id, slug, config):
    """Store a project row exactly as the legacy editor left it (S11: it stays stored)."""
    with SessionLocal() as session:
        project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == owner_id))
        project.config = config
        session.commit()


def _read_stored_config(owner_id, slug):
    with SessionLocal() as session:
        return session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == owner_id)).config


def test_project_config_writer_is_retired_and_stores_nothing(client, make_user):
    """S1/S12: no surface may write a project ceiling, and the stored row keeps its bytes."""
    owner_id = make_user("config-retired-owner", "projects-pass")
    slug = _seed_project(owner_id, "config-retired")
    seeded = {
        "instructions": "Legacy instructions stay stored (S11).",
        "skills": [{"name": "billing", "description": "Billing help", "body": "Explain billing."}],
        "tool_policy": {"opt_in_enabled": ["web.search"]},
    }
    _seed_stored_config(owner_id, slug, seeded)
    _login(client, make_user, username="config-retired-owner", create=False)

    response = client.patch(
        f"/panel/api/projects/{slug}/config",
        json={"instructions": "Always answer in Spanish."},
    )

    assert response.status_code in (404, 405)
    assert _read_stored_config(owner_id, slug) == seeded


def test_project_config_write_is_owner_scoped_and_stores_nothing(client, make_user):
    owner_a = make_user("config-owner-a", "projects-pass")
    make_user("config-owner-b", "projects-pass")
    slug = _seed_project(owner_a, "config-private")
    _login(client, make_user, username="config-owner-b", create=False)

    response = client.patch(
        f"/panel/api/projects/{slug}/config",
        json={"instructions": "Unauthorized change."},
    )

    assert response.status_code in (404, 405)
    assert _read_stored_config(owner_a, slug) == {}


def test_project_responses_no_longer_expose_the_stored_config(client, make_user):
    """S1: instructions, skills and the ceiling leave the API surface, not the database."""
    owner_id = make_user("config-hidden-owner", "projects-pass")
    slug = _seed_project(owner_id, "config-hidden")
    seeded = {
        "instructions": "Stored but not exposed.",
        "skills": [{"name": "billing", "description": "Billing help", "body": "Explain billing."}],
        "tool_policy": {"opt_in_enabled": ["web.search"]},
    }
    _seed_stored_config(owner_id, slug, seeded)
    _login(client, make_user, username="config-hidden-owner", create=False)

    detail = client.get(f"/panel/api/projects/{slug}")
    listing = client.get("/panel/api/projects")

    assert detail.status_code == 200
    assert "config" not in detail.json()["project"]
    assert listing.status_code == 200
    assert all("config" not in item for item in listing.json()["projects"])
    # The row itself is untouched: the ceiling keeps applying from where it is stored.
    assert _read_stored_config(owner_id, slug) == seeded


def test_project_agents_are_owner_scoped_and_describe_existing_capabilities(client, make_user):
    owner = make_user("agents-owner", "projects-pass")
    make_user("agents-other", "projects-pass")
    slug = _seed_project(owner, "agents-project")
    url = f"/panel/api/projects/{slug}/agents"
    assert client.get(url).status_code == 401
    _login(client, make_user, username="agents-other", create=False)
    assert client.get(url).status_code == 404
    assert client.get("/panel/api/projects/missing/agents").status_code == 404
    client.post("/panel/api/logout")
    _login(client, make_user, username="agents-owner", create=False)

    response = client.get(url)

    assert response.status_code == 200
    body = response.json()
    assert [agent["key"] for agent in body["agents"]] == ["orchestrator", "verifier", "explorer"]
    assert [agent["read_only"] for agent in body["agents"]] == [False, True, True]
    assert all(agent["name"] and agent["role"] and agent["description"] for agent in body["agents"])
    assert body["latest_run"] is None


def test_project_agents_show_latest_thread_with_live_run(client, make_user):
    owner = make_user("agents-run-owner", "projects-pass")
    slug = _seed_project(owner, "agents-run")
    with SessionLocal() as session:
        thread = InternalChatThread(
            user_id=owner, proyecto=slug, assistant_state={"live": {"run_id": "run-1", "status": "running"}},
        )
        session.add(thread)
        session.commit()
        expected_at = thread.updated_at.isoformat()
    _login(client, make_user, username="agents-run-owner", create=False)

    response = client.get(f"/panel/api/projects/{slug}/agents")

    assert response.status_code == 200
    assert response.json()["latest_run"] == {"status": "running", "tool": None, "at": expected_at}


def test_projects_listing_provisions_the_callers_general_folder_once(client, make_user):
    make_user("general-owner", "projects-pass")
    make_user("general-other", "projects-pass")
    _login(client, make_user, username="general-owner", create=False)

    first = client.get("/panel/api/projects")
    second = client.get("/panel/api/projects")

    assert first.status_code == second.status_code == 200
    generals = [row for row in second.json()["projects"] if row["slug"] == "general"]
    assert len(generals) == 1
    assert generals[0]["name"] == "General"

    client.post("/panel/api/logout")
    _login(client, make_user, username="general-other", create=False)
    other = [row for row in client.get("/panel/api/projects").json()["projects"] if row["slug"] == "general"]
    assert len(other) == 1
    assert other[0]["id"] != generals[0]["id"]


def _project_row_state(project_id: int) -> dict:
    """Every stored column of one project row, plus how many audit entries it has.

    `updated_at` is the cheap witness of a write: it only moves when a row is actually
    rewritten, so an equal value proves provisioning did not touch the row.
    """
    with SessionLocal() as session:
        row = session.get(Project, project_id)
        audits = session.scalar(
            select(func.count()).select_from(ProjectAudit).where(ProjectAudit.project_id == project_id)
        )
        return {
            "row": {
                "id": row.id, "owner_id": row.owner_id, "slug": row.slug,
                "name": row.name, "purpose": row.purpose,
                "status": getattr(row.status, "value", row.status),
                "config": row.config, "created_at": row.created_at,
                "updated_at": row.updated_at,
            },
            "audits": audits,
        }


def test_archived_general_is_reactivated_in_place_on_the_next_listing(client, make_user):
    """S4: archiving cannot leave a user without a General, and provisioning restores it.

    The row is reactivated, never replaced: it keeps its id, its folder contents and every
    other column, and the archive stays visible in the audit trail.
    """
    owner_id = make_user("general-revive", "projects-pass")
    _seed_project(owner_id, "sibling-project")
    _login(client, make_user, username="general-revive", create=False)
    provisioned = client.get("/panel/api/projects")
    general = next(row for row in provisioned.json()["projects"] if row["slug"] == "general")
    assert general["status"] == "active"
    general_id = general["id"]
    sibling_id = next(row["id"] for row in provisioned.json()["projects"] if row["slug"] == "sibling-project")
    before_archive = _project_row_state(general_id)
    sibling_before = _project_row_state(sibling_id)

    # A non-archived General is never rewritten: a repeated listing adds no row and no
    # audit entry, and leaves every column (including `updated_at`) untouched.
    assert client.get("/panel/api/projects").status_code == 200
    assert _project_row_state(general_id) == before_archive

    archived = client.post("/panel/api/projects/general/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["project"]["status"] == "archived"
    assert _project_row_state(general_id)["row"]["status"] == "archived"
    # Browsing is no longer the only way back: binding a thread to General revives the same
    # row too, which `test_archived_general_binds_a_thread_without_listing_first` covers.
    # This test keeps the listing path, the one that has to repair the folder for the rail.

    listed = client.get("/panel/api/projects")
    assert listed.status_code == 200
    revived = [row for row in listed.json()["projects"] if row["slug"] == "general"]
    assert len(revived) == 1
    assert revived[0]["id"] == general_id
    assert revived[0]["status"] == "active"

    after_revive = _project_row_state(general_id)
    # Same row: only `status` (and the timestamp the UPDATE necessarily moves) changed.
    unchanged = ("id", "owner_id", "slug", "name", "purpose", "config", "created_at")
    assert {key: after_revive["row"][key] for key in unchanged} == {
        key: before_archive["row"][key] for key in unchanged
    }
    assert after_revive["row"]["status"] == "active"
    assert after_revive["row"]["updated_at"] >= before_archive["row"]["updated_at"]
    assert after_revive["audits"] == before_archive["audits"] + 2  # archive, reactivate
    # An unrelated project of the same user is not part of the repair.
    assert _project_row_state(sibling_id) == sibling_before

    thread = client.post("/panel/api/chat/threads", json={"proyecto": "general"})
    assert thread.status_code == 201, thread.text
    assert thread.json()["thread"]["proyecto"] == "general"


def test_archived_general_binds_a_thread_without_listing_first(client, make_user):
    """S4: a conversation in General works with no prior listing to revive the folder.

    Archiving writes a status; it does not remove the folder. The user asked for a
    conversation in their own General, and that request — not browsing — is what has to
    leave them a usable folder: it revives the same row, with its contents and its audit
    trail, before the thread is bound to it.
    """
    owner_id = make_user("general-bind", "projects-pass")
    _login(client, make_user, username="general-bind", create=False)
    listing = client.get("/panel/api/projects")
    general_id = next(row["id"] for row in listing.json()["projects"] if row["slug"] == "general")
    with SessionLocal() as session:
        folder = ProjectFolder(project_id=general_id, name="contracts")
        session.add(folder)
        session.flush()
        session.add(ProjectFile(
            project_id=general_id, owner_id=owner_id, folder_id=folder.id,
            filename="contract.txt", content_type="text/plain", size=8,
            sha256="0" * 64, stored_path="/tmp/general-bind-contract.txt",
        ))
        session.commit()
    before_archive = _project_row_state(general_id)
    assert client.post("/panel/api/projects/general/archive").status_code == 200

    # A fresh panel session that has not listed projects: nothing in it has revived the
    # folder yet, so the thread creation is the only thing that can.
    assert client.post("/panel/api/logout").status_code == 200
    _login(client, make_user, username="general-bind", create=False)

    thread = client.post("/panel/api/chat/threads", json={"proyecto": "general"})

    assert thread.status_code == 201, thread.text
    assert thread.json()["thread"]["proyecto"] == "general"
    after = _project_row_state(general_id)
    unchanged = ("id", "owner_id", "slug", "name", "purpose", "config", "created_at")
    assert {key: after["row"][key] for key in unchanged} == {
        key: before_archive["row"][key] for key in unchanged
    }
    assert after["row"]["status"] == "active"
    assert after["audits"] == before_archive["audits"] + 2  # archive, reactivate
    with SessionLocal() as session:
        generals = session.scalars(
            select(Project).where(
                Project.owner_id == owner_id, func.lower(func.btrim(Project.slug)) == "general"
            )
        ).all()
        folders = session.scalars(
            select(ProjectFolder).where(ProjectFolder.project_id == general_id)
        ).all()
        files = session.scalars(
            select(ProjectFile).where(ProjectFile.project_id == general_id)
        ).all()
    assert [row.id for row in generals] == [general_id]
    assert [(row.name, row.parent_id) for row in folders] == [("contracts", None)]
    assert [(row.filename, row.sha256, row.folder_id) for row in files] == [
        ("contract.txt", "0" * 64, folders[0].id)
    ]
