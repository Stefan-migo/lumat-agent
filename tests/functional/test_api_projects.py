"""Owner-scoped project browse and creation contract (PNL-APP-27)."""

from sqlalchemy import select

from app.db import SessionLocal
from app.models import InternalChatThread, Project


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


def test_project_config_update_saves_instructions_and_persists(client, make_user):
    owner_id = make_user("config-owner", "projects-pass")
    slug = _seed_project(owner_id, "config-save")
    _login(client, make_user, username="config-owner", create=False)

    response = client.patch(
        f"/panel/api/projects/{slug}/config",
        json={"instructions": "Always answer in Spanish."},
    )

    assert response.status_code == 200
    assert response.json()["project"]["config"]["instructions"] == "Always answer in Spanish."
    detail = client.get(f"/panel/api/projects/{slug}")
    assert detail.status_code == 200
    assert detail.json()["project"]["config"]["instructions"] == "Always answer in Spanish."


def test_project_config_update_preserves_unmodified_fields(client, make_user):
    owner_id = make_user("config-merge-owner", "projects-pass")
    slug = _seed_project(owner_id, "config-merge")
    with SessionLocal() as session:
        project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == owner_id))
        project.config = {"skills": [{"name": "billing", "description": "Billing help", "body": "Explain billing."}]}
        session.commit()
    _login(client, make_user, username="config-merge-owner", create=False)

    response = client.patch(
        f"/panel/api/projects/{slug}/config",
        json={"instructions": "Use concise answers."},
    )

    assert response.status_code == 200
    config = response.json()["project"]["config"]
    assert config["instructions"] == "Use concise answers."
    assert config["skills"] == [{"name": "billing", "description": "Billing help", "body": "Explain billing."}]


def test_project_config_update_is_owner_scoped(client, make_user):
    owner_a = make_user("config-owner-a", "projects-pass")
    make_user("config-owner-b", "projects-pass")
    slug = _seed_project(owner_a, "config-private")
    _login(client, make_user, username="config-owner-b", create=False)

    response = client.patch(
        f"/panel/api/projects/{slug}/config",
        json={"instructions": "Unauthorized change."},
    )

    assert response.status_code == 404
    with SessionLocal() as session:
        project = session.scalar(select(Project).where(Project.slug == slug, Project.owner_id == owner_a))
        assert project.config == {}


def test_project_config_update_rejects_invalid_payloads(client, make_user):
    owner_id = make_user("config-validation-owner", "projects-pass")
    slug = _seed_project(owner_id, "config-validation")
    _login(client, make_user, username="config-validation-owner", create=False)

    extra = client.patch(f"/panel/api/projects/{slug}/config", json={"unknown": "value"})
    invalid_tool = client.patch(
        f"/panel/api/projects/{slug}/config",
        json={"tool_policy": {"opt_in_enabled": ["not-a-real-tool"]}},
    )

    assert extra.status_code == 422
    assert invalid_tool.status_code == 422


def test_project_config_update_missing_project_returns_404(client, make_user):
    _login(client, make_user)

    response = client.patch("/panel/api/projects/missing/config", json={"instructions": "No project."})

    assert response.status_code == 404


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
