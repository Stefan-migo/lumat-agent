"""T1.1 integration tests — schema migration + migrate.sh runner.

Runs `db/migrate.sh` against a reachable pgvector and asserts the design
Data Model acceptance criteria:

- applies cleanly twice (idempotent via schema_migrations)
- all 10 tables exist (+ schema_migrations)
- `customers.phone_e164` UNIQUE
- partial unique index on `messages.wamid` (inbound only)
- HNSW index on `kb_chunks.embedding` (vector_cosine_ops, m=16, ef_construction=64)
- app DB role: INSERT+SELECT only on `audit_log` (append-only, SH-5),
  full CRUD on business tables

The runner connects as the admin role from the shared test database derivation
and creates the least-privilege `app` role itself; tests connect as `app` via
TEST_APP_DB_URL to verify grants.
"""

import filecmp
import os
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from _testdb import admin_database_url, database_url, libpq_database_url  # noqa: E402
from tests.integration.conftest import run_migrate  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN_DB_URL = admin_database_url()
APP_URL = os.environ.get("TEST_APP_DB_URL") or libpq_database_url(database_url())

EXPECTED_TABLES = {
    "customers",
    "users",
    "conversations",
    "messages",
    "conversation_events",
    "kb_documents",
    "kb_chunks",
    "settings",
    "audit_log",
    "customer_notes",  # 002_customer_notes.sql (CR-4 internal staff notes)
    "customer_equipment",  # 035_customer_equipment.sql (D5)
    "commitments",  # 066_commitments.sql (D6)
    "cases",
    "memories",  # 009_memory.sql (MEM-1 persistent memory layer)
    "memory_relations",
    "memory_observations",
    "technician_availability",
    "technician_weekly_schedule",
    "appointments",
    "appointment_history",
    "appointment_calendar_sync",
    "notification_template_versions",
    "notification_operations",
    "notification_attempts",
    "notification_contexts",
    "contextual_resolutions",
    "domain_events",
    "automation_rules",
    "automation_executions",
    "automation_installations",  # 045_automation_installations.sql (recipe installations)
    "panel_notifications",
    "notification_preferences",
    "push_subscriptions",
    "internal_chat_threads",
    "internal_chat_messages",
    "assistant_attachments",  # 022_assistant_attachments.sql (assistant file attachments)
    "projects",  # 024_projects.sql (agent-owned project registry)
    "project_aliases",
    "project_audit",
    "project_files",  # 042_project_files.sql (durable project-scoped file store)
    "project_folders",  # 055_project_folders.sql (folders that group project files)
    "assistant_artifacts",  # 044_assistant_artifacts.sql (assistant-produced files)
    "panel_secrets",  # 053_panel_secrets.sql (encrypted panel-managed credentials)
    "panel_sessions",  # 069_panel_sessions.sql (revocable per-device remember credentials)
    "mcp_connections",  # 077_mcp_connections.sql (lumat-mcp S10/S14/S18 connections)
    "mcp_credentials",  # 077_mcp_connections.sql (hashed access/refresh credentials)
    "mcp_authorization_codes",  # 078_mcp_authorization_codes.sql (single-use, hashed codes)
    "mcp_rate_events",  # 079_mcp_rate_events.sql (lumat-mcp S20 rolling quota window)
    "mcp_clients",  # 080_mcp_clients.sql (lumat-mcp S23 DCR-registered OAuth clients)
    "ops_heartbeats",  # 082_ops_heartbeats.sql (Feature 0 T2 worker/sweep heartbeats)
    "meta_templates",  # 084_meta_templates.sql (S7 read-only Meta template snapshot)
    "notification_recipients",  # 087_notification_recipients.sql (Initiative 1 T1 global recipients)
    "llm_usage_events",  # 092_llm_usage_events.sql (ISSUES-F4 measurement ledger)
    "schema_migrations",
}


@pytest.fixture()
def admin_conn():
    # autocommit: each statement standalone so raised constraint/privilege
    # errors don't poison a transaction for the following assertions
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        yield conn


@pytest.fixture()
def app_conn():
    with psycopg.connect(APP_URL, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module", autouse=True)
def clean_db(migrated_db):
    """Reset all tables before this module's tests (dedicated test DB only)."""
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_attempts, notification_operations, settings, audit_log, kb_chunks, kb_documents, "
            "conversation_events, cases, messages, conversations, users, customers, "
            "customer_notes, memories, memory_relations, memory_observations "
            "RESTART IDENTITY CASCADE"
        )
    yield


# --- idempotency -----------------------------------------------------------

def test_migrate_applies_cleanly_twice(migrated_db):
    """Acceptance: applies cleanly twice (idempotent)."""
    first = run_migrate()
    assert first.returncode == 0, first.stderr
    second = run_migrate()
    assert second.returncode == 0, second.stderr
    # second run must skip (not re-apply) the initial migration
    assert "skip 001_init" in second.stdout


def _migration_number(migration: Path) -> int:
    return int(migration.stem.split("_", 1)[0])


def _runner_dir(root: Path, migrations: list[Path]) -> Path:
    """A directory holding the real migrate.sh (byte-identical) beside the given migrations.

    The runner anchors its migration directory to its own location (`db/migrate.sh:21`), so a
    byte-identical copy beside a chosen subset is the only way to reach a schema below the latest
    one without touching the runner or the migrations themselves.
    """
    original = REPO_ROOT / "db" / "migrate.sh"
    runner = root / "migrate.sh"
    root.mkdir()
    shutil.copy2(original, runner)
    assert filecmp.cmp(original, runner, shallow=False)
    directory = root / "migrations"
    directory.mkdir()
    for migration in migrations:
        (directory / migration.name).symlink_to(migration)
    return runner


@contextmanager
def _scratch_migration_db(tmp_path: Path, before: int, target: int):
    """Yield an isolated database scaffolded before target, plus its migration runner."""
    admin_parts = conninfo_to_dict(ADMIN_DB_URL)
    scratch_name = f"{admin_parts['dbname']}_mig{target:03}_{uuid4().hex}"
    scratch_url = make_conninfo(**{**admin_parts, "dbname": scratch_name})
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(scratch_name)))
    migrations = sorted((REPO_ROOT / "db" / "migrations").glob("*.sql"))
    migration_env = os.environ.copy()
    migration_env.update({
        "DATABASE_URL": scratch_url, "APP_DB_PASSWORD": "app",
        "PYTHON": str(REPO_ROOT / ".venv" / "bin" / "python"),
    })

    def migrate(runner: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(runner)], env=migration_env, capture_output=True,
            text=True, timeout=60,
        )

    try:
        scaffold = migrate(_runner_dir(
            tmp_path / "scaffold",
            [m for m in migrations if _migration_number(m) <= before],
        ))
        assert scaffold.returncode == 0, f"scaffold failed:\n{scaffold.stdout}\n{scaffold.stderr}"
        target_runner = _runner_dir(
            tmp_path / "target", [m for m in migrations if _migration_number(m) == target]
        )
        with psycopg.connect(scratch_url, autocommit=True) as conn:
            yield conn, lambda: migrate(target_runner), migrations
    finally:
        with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(scratch_name)))


def test_migration_030_preserves_existing_project_rows(tmp_path):
    """Applying 030 to a real 029 database preserves and renames existing rows."""
    admin_parts = conninfo_to_dict(ADMIN_DB_URL)
    database_name = admin_parts["dbname"]
    # Unpredictable per run, and never pre-dropped: DROP DATABASE IF EXISTS against a guessable name
    # could destroy a database this test never created. The name is dropped only after the test has
    # created it.
    scratch_name = f"{database_name}_mig030_{uuid4().hex}"
    scratch_url = make_conninfo(**{**admin_parts, "dbname": scratch_name})

    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} ").format(sql.Identifier(scratch_name)))

    try:
        target = 30
        migrations = sorted((REPO_ROOT / "db" / "migrations").glob("*.sql"))
        migration_env = os.environ.copy()
        migration_env.update(
            {
                "DATABASE_URL": scratch_url,
                "APP_DB_PASSWORD": "app",
                "PYTHON": str(REPO_ROOT / ".venv" / "bin" / "python"),
            }
        )

        def migrate(runner: Path, label: str) -> None:
            result = subprocess.run(
                ["bash", str(runner)],
                env=migration_env,
                capture_output=True,
                text=True,
                timeout=45,
            )
            assert result.returncode == 0, (
                f"{label} failed:\nstdout={result.stdout}\nstderr={result.stderr}"
            )

        migrate(
            _runner_dir(
                tmp_path / "scaffold",
                [m for m in migrations if _migration_number(m) < target],
            ),
            "029 scaffold",
        )

        with psycopg.connect(scratch_url, autocommit=True) as conn:
            labels = conn.execute(
                "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'memory_visibility' ORDER BY enumsortorder"
            ).fetchall()
            assert labels == [("thread",), ("project",)]
            assert conn.execute(
                "SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'memory_visibility' AND enumlabel = 'global'"
            ).fetchone() is None
            assert conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone() == ("029_memory_relation_resolution",)

            embedding = "[" + ",".join("0.1" for _ in range(384)) + "]"
            agent_id = conn.execute(
                "INSERT INTO memories (scope, entity_id, titulo, contenido, embedding, visibility) "
                "VALUES ('agent', 'agent:default', 'agent row', 'pre-030', %s::vector, 'project') "
                "RETURNING id",
                (embedding,),
            ).fetchone()[0]
            panel_id = conn.execute(
                "INSERT INTO memories (scope, entity_id, titulo, contenido, embedding) "
                "VALUES ('panel', 'thread:1', 'panel row', 'pre-030', %s::vector) RETURNING id",
                (embedding,),
            ).fetchone()[0]
            assert conn.execute("SELECT count(*) FROM memories").fetchone() == (2,)

        # Only 030 travels in this directory, so a later migration can never be applied here and
        # change this test's outcome.
        migrate(
            _runner_dir(
                tmp_path / "final",
                [m for m in migrations if _migration_number(m) == target],
            ),
            "030 migration",
        )

        with psycopg.connect(scratch_url, autocommit=True) as conn:
            labels = conn.execute(
                "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'memory_visibility' ORDER BY enumsortorder"
            ).fetchall()
            assert labels == [("thread",), ("global",)]
            assert conn.execute("SELECT count(*) FROM memories").fetchone() == (2,)
            assert conn.execute(
                "SELECT visibility FROM memories WHERE id = %s", (agent_id,)
            ).fetchone() == ("global",)
            assert conn.execute(
                "SELECT visibility FROM memories WHERE id = %s", (panel_id,)
            ).fetchone() == ("thread",)

            constraint = conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'memories_visibility_scope_coherence'"
            ).fetchone()[0]
            assert "(visibility = 'global'::memory_visibility)" in constraint
            assert "((scope)::text = 'agent'::text)" in constraint

            assert conn.execute(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'memories' AND column_name = 'visibility'"
            ).fetchone() == ("'thread'::memory_visibility",)

            with pytest.raises(psycopg.Error):
                conn.execute(
                    "INSERT INTO memories (scope, entity_id, titulo, contenido, embedding, visibility) "
                    "VALUES ('panel', 'thread:global-rejected', 'rejected', '030', %s::vector, 'global')",
                    (embedding,),
                )
    finally:
        with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} ").format(sql.Identifier(scratch_name)))


def test_migration_031_binds_existing_threads_to_default(tmp_path):
    """Applying 031 to a populated 030 database backfills the default namespace."""
    admin_parts = conninfo_to_dict(ADMIN_DB_URL)
    database_name = admin_parts["dbname"]
    scratch_name = f"{database_name}_mig031_{uuid4().hex}"
    scratch_url = make_conninfo(**{**admin_parts, "dbname": scratch_name})

    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} ").format(sql.Identifier(scratch_name)))

    try:
        migrations = sorted((REPO_ROOT / "db" / "migrations").glob("*.sql"))
        migration_env = os.environ.copy()
        migration_env.update(
            {
                "DATABASE_URL": scratch_url,
                "APP_DB_PASSWORD": "app",
                "PYTHON": str(REPO_ROOT / ".venv" / "bin" / "python"),
            }
        )

        def migrate(runner: Path, label: str) -> None:
            result = subprocess.run(
                ["bash", str(runner)],
                env=migration_env,
                capture_output=True,
                text=True,
                timeout=45,
            )
            assert result.returncode == 0, (
                f"{label} failed:\nstdout={result.stdout}\nstderr={result.stderr}"
            )

        migrate(
            _runner_dir(
                tmp_path / "scaffold",
                [m for m in migrations if _migration_number(m) <= 30],
            ),
            "030 scaffold",
        )

        with psycopg.connect(scratch_url, autocommit=True) as conn:
            user_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES ('migration-031', 'test') "
                "RETURNING id"
            ).fetchone()[0]
            thread_id = conn.execute(
                "INSERT INTO internal_chat_threads (user_id) VALUES (%s) RETURNING id",
                (user_id,),
            ).fetchone()[0]
            before = conn.execute(
                "SELECT column_name, data_type, character_maximum_length, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_name = 'internal_chat_threads' "
                "ORDER BY ordinal_position"
            ).fetchall()

        migrate(
            _runner_dir(
                tmp_path / "final",
                [m for m in migrations if _migration_number(m) == 31],
            ),
            "031 migration",
        )

        with psycopg.connect(scratch_url, autocommit=True) as conn:
            assert conn.execute(
                "SELECT proyecto FROM internal_chat_threads WHERE id = %s", (thread_id,)
            ).fetchone() == ("default",)
            project_column = conn.execute(
                "SELECT data_type, character_maximum_length, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_name = 'internal_chat_threads' "
                "AND column_name = 'proyecto'"
            ).fetchone()
            assert project_column == (
                "character varying", 100, "NO", "'default'::character varying"
            )
            after = conn.execute(
                "SELECT column_name, data_type, character_maximum_length, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_name = 'internal_chat_threads' "
                "AND column_name <> 'proyecto' ORDER BY ordinal_position"
            ).fetchall()
            assert after == before
    finally:
        with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} ").format(sql.Identifier(scratch_name)))


@pytest.mark.parametrize("admin_count", [1, 2])
def test_migration_034_backfills_only_owned_project_axis_memory(tmp_path, admin_count):
    """D9 assigns legacy project and panel/agent memory only when one admin exists."""
    admin_parts = conninfo_to_dict(ADMIN_DB_URL)
    scratch_name = f"{admin_parts['dbname']}_mig034_{uuid4().hex}"
    scratch_url = make_conninfo(**{**admin_parts, "dbname": scratch_name})
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} ").format(sql.Identifier(scratch_name)))

    try:
        migrations = sorted((REPO_ROOT / "db" / "migrations").glob("*.sql"))
        migration_env = os.environ.copy()
        migration_env.update({
            "DATABASE_URL": scratch_url,
            "APP_DB_PASSWORD": "app",
            "PYTHON": str(REPO_ROOT / ".venv" / "bin" / "python"),
        })

        def migrate(runner: Path, label: str) -> None:
            result = subprocess.run(
                ["bash", str(runner)], env=migration_env, capture_output=True,
                text=True, timeout=60,
            )
            assert result.returncode == 0, (
                f"{label} failed:\nstdout={result.stdout}\nstderr={result.stderr}"
            )

        migrate(
            _runner_dir(tmp_path / "pre034", [m for m in migrations if _migration_number(m) <= 33]),
            "033 scaffold",
        )
        with psycopg.connect(scratch_url, autocommit=True) as conn:
            user_ids = [conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (%s, 'test', 'admin') RETURNING id",
                (f"migration-034-admin-{i}",),
            ).fetchone()[0] for i in range(admin_count)]
            embedding = "[" + ",".join("0.1" for _ in range(384)) + "]"
            conn.execute(
                "INSERT INTO projects (slug, name, purpose, purpose_embedding) "
                "VALUES ('legacy-project', 'Legacy', 'Legacy project', %s::vector)", (embedding,),
            )
            memory_ids = {}
            for label, project, scope, entity in (
                ("panel", "legacy-project", "panel", "thread:legacy"),
                ("agent", "legacy-project", "agent", "agent:legacy-project"),
                ("customer", "legacy-project", "customer", "customer:1"),
                ("default", "default", "agent", "agent:default"),
            ):
                memory_ids[label] = conn.execute(
                    "INSERT INTO memories (proyecto, scope, entity_id, titulo, contenido, embedding, visibility) "
                    "VALUES (%s, %s, %s, %s, 'legacy', %s::vector, %s) RETURNING id",
                    (project, scope, entity, label, embedding, "global" if scope == "agent" else "thread"),
                ).fetchone()[0]

        migration = next(m for m in migrations if _migration_number(m) == 34)
        migrate(_runner_dir(tmp_path / "034", [migration]), "034 migration")
        with psycopg.connect(scratch_url, autocommit=True) as conn:
            expected_owner = user_ids[0] if admin_count == 1 else None
            assert conn.execute("SELECT owner_id FROM projects WHERE slug='legacy-project'").fetchone() == (expected_owner,)
            owners = dict(conn.execute(
                "SELECT titulo, owner_id FROM memories WHERE id = ANY(%s)",
                (list(memory_ids.values()),),
            ).fetchall())
            assert owners == {
                "panel": expected_owner,
                "agent": expected_owner,
                "customer": None,
                "default": None,
            }
            # Re-applying the SQL itself is a no-op, including the multi-admin case.
            conn.execute(migration.read_text())
            assert dict(conn.execute(
                "SELECT titulo, owner_id FROM memories WHERE id = ANY(%s)",
                (list(memory_ids.values()),),
            ).fetchall()) == owners
    finally:
        with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} ").format(sql.Identifier(scratch_name)))


def test_migration_034_backfills_alias_owner_from_project_and_leaves_default_unowned(tmp_path):
    with _scratch_migration_db(tmp_path, 33, 34) as (conn, apply_034, _):
        admin = conn.execute(
            "INSERT INTO users (username, password_hash, role) VALUES ('alias-admin', 'test', 'admin') RETURNING id"
        ).fetchone()[0]
        vector = "[" + ",".join("0.0" for _ in range(384)) + "]"
        legacy = conn.execute(
            "INSERT INTO projects (slug, name, purpose, purpose_embedding) VALUES ('legacy-owned', 'Legacy', 'p', %s::vector) RETURNING id",
            (vector,),
        ).fetchone()[0]
        # The 033 scaffold already seeds the business-shared `default` project.
        default = conn.execute("SELECT id FROM projects WHERE slug = 'default'").fetchone()[0]
        conn.execute(
            "INSERT INTO project_aliases (project_id, alias) VALUES (%s, 'legacy-owned'), (%s, 'default-alias')",
            (legacy, default),
        )
        result = apply_034()
        assert result.returncode == 0, f"034 failed:\n{result.stdout}\n{result.stderr}"
        assert dict(conn.execute(
            "SELECT alias, owner_id FROM project_aliases ORDER BY alias"
        ).fetchall()) == {
            "default-alias": None, "legacy-owned": admin,
        }


def test_migration_034_alias_unique_constraint_is_owner_scoped(tmp_path):
    with _scratch_migration_db(tmp_path, 33, 34) as (conn, apply_034, _):
        owners = [conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
            (f"alias-unique-{i}",),
        ).fetchone()[0] for i in range(2)]
        vector = "[" + ",".join("0.0" for _ in range(384)) + "]"
        projects = [conn.execute(
            "INSERT INTO projects (slug, name, purpose, purpose_embedding) VALUES (%s, 'p', 'p', %s::vector) RETURNING id",
            (f"alias-project-{i}", vector),
        ).fetchone()[0] for i in range(2)]
        result = apply_034()
        assert result.returncode == 0, f"034 failed:\n{result.stdout}\n{result.stderr}"
        for owner, project in zip(owners, projects):
            conn.execute(
                "INSERT INTO project_aliases (project_id, alias, owner_id) VALUES (%s, 'shared-alias', %s)",
                (project, owner),
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO project_aliases (project_id, alias, owner_id) VALUES (%s, 'shared-alias', %s)",
                (projects[0], owners[0]),
            )


def test_migration_034_collision_premises_are_unreachable_in_legacy_schema(tmp_path):
    """Legacy uniqueness makes the 034 alias/composite-key collision risks in odd/tasks/usuarios-aislamiento.md structurally unreachable."""
    with _scratch_migration_db(tmp_path, 33, 34) as (conn, _, _):
        vector = "[" + ",".join("0.0" for _ in range(384)) + "]"
        projects = [conn.execute(
            "INSERT INTO projects (slug, name, purpose, purpose_embedding) VALUES (%s, 'p', 'p', %s::vector) RETURNING id",
            (f"legacy-collision-project-{i}", vector),
        ).fetchone()[0] for i in range(2)]
        conn.execute("INSERT INTO project_aliases (project_id, alias) VALUES (%s, 'legacy-collision')", (projects[0],))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO project_aliases (project_id, alias) VALUES (%s, 'legacy-collision')", (projects[1],))

        memory = (
            "INSERT INTO memories (proyecto, scope, entity_id, topic_key, titulo, contenido, embedding, visibility) "
            "VALUES ('legacy-collision', 'agent', 'agent:collision', 'same-topic', %s, 'legacy', %s::vector, 'global')"
        )
        conn.execute(memory, ("first", vector))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(memory, ("second", vector))


def test_migration_034_rollback_precondition_fails_when_owners_share_a_slug(tmp_path):
    """Evidence: 034's documented rollback requires no two owners to share a slug."""
    with _scratch_migration_db(tmp_path, 33, 34) as (conn, apply_034, _):
        owners = [conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
            (f"rollback-slug-owner-{i}",),
        ).fetchone()[0] for i in range(2)]
        vector = "[" + ",".join("0.0" for _ in range(384)) + "]"
        result = apply_034()
        assert result.returncode == 0, f"034 failed:\n{result.stdout}\n{result.stderr}"
        for owner in owners:
            conn.execute(
                "INSERT INTO projects (slug, name, purpose, purpose_embedding, owner_id) "
                "VALUES ('same-slug', 'p', 'p', %s::vector, %s)",
                (vector, owner),
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "CREATE UNIQUE INDEX uq_projects_normalized_slug ON projects (lower(btrim(slug)))"
            )


def test_migration_037_rejects_same_owner_duplicate_normalized_hash(tmp_path):
    with _scratch_migration_db(tmp_path, 36, 37) as (conn, apply_037, _):
        owners = [conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
            (f"dedup-owner-{uuid4().hex}",),
        ).fetchone()[0] for _ in range(2)]
        vector = "[" + ",".join("0.0" for _ in range(384)) + "]"
        result = apply_037()
        assert result.returncode == 0, f"037 failed:\n{result.stdout}\n{result.stderr}"
        for owner in owners:
            conn.execute(
                "INSERT INTO memories (owner_id, proyecto, scope, entity_id, topic_key, titulo, contenido, embedding, normalized_hash, visibility) "
                "VALUES (%s, 'dedup-project', 'agent', 'agent:dedup', %s, 'fact', 'same', %s::vector, 'same-hash', 'global')",
                (owner, f"topic-{owner}", vector),
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO memories (owner_id, proyecto, scope, entity_id, topic_key, titulo, contenido, embedding, normalized_hash, visibility) "
                "VALUES (%s, 'dedup-project', 'agent', 'agent:dedup', 'another-topic', 'fact', 'same', %s::vector, 'same-hash', 'global')",
                (owners[0], vector),
            )


def test_migration_037_documented_rollback_fails_with_cross_owner_hash_duplicates(tmp_path):
    """Evidence: 037's documented rollback fails when cross-owner hash duplicates exist."""
    with _scratch_migration_db(tmp_path, 36, 37) as (conn, apply_037, migrations):
        owners = [conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
            (f"rollback-owner-{uuid4().hex}",),
        ).fetchone()[0] for _ in range(2)]
        vector = "[" + ",".join("0.0" for _ in range(384)) + "]"
        result = apply_037()
        assert result.returncode == 0, f"037 failed:\n{result.stdout}\n{result.stderr}"
        for owner in owners:
            conn.execute(
                "INSERT INTO memories (owner_id, proyecto, scope, entity_id, topic_key, titulo, contenido, embedding, normalized_hash, visibility) "
                "VALUES (%s, 'rollback-project', 'agent', 'agent:rollback', %s, 'fact', 'same', %s::vector, 'rollback-hash', 'global')",
                (owner, f"topic-{owner}", vector),
            )
        rollback = "\n".join(line.split("-- Rollback: ", 1)[1] for line in next(
            migration for migration in migrations if _migration_number(migration) == 37
        ).read_text().splitlines() if line.startswith("-- Rollback: "))
        with pytest.raises(psycopg.errors.UniqueViolation) as error:
            conn.execute(rollback)
        assert "uq_memories_normalized_content" in str(error.value)


def test_migration_039_user_profile_constraints_and_rollback(tmp_path):
    with _scratch_migration_db(tmp_path, 38, 39) as (conn, apply_039, migrations):
        result = apply_039()
        assert result.returncode == 0, f"039 failed:\n{result.stdout}\n{result.stderr}"
        columns = conn.execute(
            "SELECT column_name, character_maximum_length, is_nullable "
            "FROM information_schema.columns WHERE table_name='users' "
            "AND column_name IN ('email', 'name', 'phone', 'position') ORDER BY column_name"
        ).fetchall()
        assert columns == [
            ("email", 200, "YES"), ("name", 200, "YES"),
            ("phone", 30, "YES"), ("position", 120, "YES"),
        ]
        indexes = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname='uq_users_lower_email'"
        ).fetchone()
        assert indexes and "lower((email)::text)" in indexes[0] and "WHERE (email IS NOT NULL)" in indexes[0]
        conn.execute("INSERT INTO users (username, password_hash, email) VALUES ('profile-039-a', 'x', 'Case@Example.com')")
        conn.execute("INSERT INTO users (username, password_hash) VALUES ('profile-039-null-a', 'x'), ('profile-039-null-b', 'x')")
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO users (username, password_hash, email) VALUES ('profile-039-b', 'x', 'case@example.COM')")
        migration = next(item for item in migrations if _migration_number(item) == 39)
        rollback = "\n".join(
            line.split("-- Rollback: ", 1)[1]
            for line in migration.read_text().splitlines()
            if line.startswith("-- Rollback: ")
        )
        conn.execute(rollback)
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_name='users' "
            "AND column_name IN ('email', 'name', 'phone', 'position')"
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT count(*) FROM pg_indexes WHERE indexname='uq_users_lower_email'"
        ).fetchone() == (0,)


def test_migration_047_calendar_sync_cascades_for_app_role(tmp_path):
    with _scratch_migration_db(tmp_path, 46, 47) as (conn, apply_047, _):
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56904700001') RETURNING id"
        ).fetchone()[0]
        user_id = conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
            (f"migration-047-{uuid4().hex}",),
        ).fetchone()[0]
        case_id = conn.execute(
            "INSERT INTO cases (customer_id, service) VALUES (%s, 'visit') RETURNING id",
            (customer_id,),
        ).fetchone()[0]
        appointment_id = conn.execute(
            "INSERT INTO appointments (service, customer_id, case_id, technician_id, local_start, timezone, "
            "starts_at, ends_at, duration_minutes) VALUES ('visit', %s, %s, %s, now(), 'UTC', now(), "
            "now() + interval '1 hour', 60) RETURNING id",
            (customer_id, case_id, user_id),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO appointment_calendar_sync (appointment_id, uid, idempotency_key, timezone) "
            "VALUES (%s, 'migration-047@example.test', 'migration-047', 'UTC')",
            (appointment_id,),
        )
        result = apply_047()
        assert result.returncode == 0, f"047 failed:\n{result.stdout}\n{result.stderr}"

        app_parts = conninfo_to_dict(conn.info.dsn)
        app_parts.update(user="app", password="app")
        with psycopg.connect(make_conninfo(**app_parts), autocommit=True) as app_conn:
            app_conn.execute("DELETE FROM appointments WHERE id = %s", (appointment_id,))
        assert conn.execute(
            "SELECT count(*) FROM appointment_calendar_sync WHERE appointment_id = %s", (appointment_id,)
        ).fetchone() == (0,)


def test_migration_052_adds_memory_handoff_column(tmp_path):
    with _scratch_migration_db(tmp_path, 51, 52) as (conn, apply_052, _):
        result = apply_052()
        assert result.returncode == 0, f"052 failed:\n{result.stdout}\n{result.stderr}"
        column = conn.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'memories' AND column_name = 'handoff'"
        ).fetchone()
        assert column == ("boolean", "NO", "false")


def test_migration_056_adds_the_technician_visit_state_axis(tmp_path):
    """056 adds the orthogonal field-state axis as a new type, never touching appointment_status."""
    with _scratch_migration_db(tmp_path, 55, 56) as (conn, apply_056, _):
        result = apply_056()
        assert result.returncode == 0, f"056 failed:\n{result.stdout}\n{result.stderr}"

        columns = conn.execute(
            "SELECT column_name, udt_name, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'appointments' AND column_name IN ('technician_state', 'technician_state_at') "
            "ORDER BY column_name"
        ).fetchall()
        assert columns == [
            ("technician_state", "technician_visit_state", "YES"),
            ("technician_state_at", "timestamptz", "YES"),
        ]
        labels = conn.execute(
            "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = 'technician_visit_state' ORDER BY e.enumsortorder"
        ).fetchall()
        assert labels == [("en_route",), ("arrived",)]
        # The visit lifecycle enum is untouched by this axis.
        status_labels = conn.execute(
            "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = 'appointment_status' ORDER BY e.enumsortorder"
        ).fetchall()
        assert status_labels == [("booked",), ("cancelled",), ("completed",), ("no_show",)]


def test_migration_059_allows_user_global_and_preserves_visibility_coherence(tmp_path):
    with _scratch_migration_db(tmp_path, 58, 59) as (conn, apply_059, _):
        result = apply_059()
        assert result.returncode == 0, f"059 failed:\n{result.stdout}\n{result.stderr}"
        embedding = "[" + ",".join("0.1" for _ in range(384)) + "]"

        conn.execute(
            "INSERT INTO memories (scope, entity_id, titulo, contenido, embedding, visibility) "
            "VALUES ('user', 'user:7', 'user fact', 'accepted', %s::vector, 'global')",
            (embedding,),
        )
        conn.execute(
            "INSERT INTO memories (scope, entity_id, titulo, contenido, embedding, visibility) "
            "VALUES ('customer', 'customer:7', 'customer fact', 'accepted', %s::vector, 'thread')",
            (embedding,),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO memories (scope, entity_id, titulo, contenido, embedding, visibility) "
                "VALUES ('panel', 'thread:bad', 'bad', 'rejected', %s::vector, 'global')",
                (embedding,),
            )
        constraint = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'memories_visibility_scope_coherence'"
        ).fetchone()[0]
        assert "visibility = 'global'" in constraint
        assert "agent" in constraint and "user" in constraint


def test_schema_migrations_records_version(migrated_db, admin_conn):
    rows = admin_conn.execute(
        "SELECT version FROM schema_migrations ORDER BY version"
    ).fetchall()
    assert rows == [
        ("001_init",),
        ("002_customer_notes",),
        ("003_conversation_captured_data",),
        ("004_case_emergency",),
        ("005_case_emergency_ack",),
        ("006_handoff_deriva",),
        ("007_case_created_at",),
        ("008_local_embeddings",),
        ("009_memory",),
        ("010_h2_human_inbox",),
        ("011_h3_scheduling",),
        ("012_h3_calendar_templates",),
        ("013_h3_notifications",),
        ("014_h4_automations_chat_pwa",),
        ("015_h4_automations",),
        ("016_h4_notification_center",),
        ("017_h4_internal_chat",),
        ("018_conversation_realtime",),
        ("019_tecnico_role",),
        ("020_assistant_metadata",),
        ("022_assistant_attachments",),
        ("023_panel_cost_llm",),
        ("024_projects",),
        ("025_internal_chat_thread_title",),
        ("026_memory_provenance",),
        ("027_kb_visibility",),
        ("028_memory_dedup",),
        ("029_memory_relation_resolution",),
        ("030_memory_visibility_global",),
        ("031_internal_chat_thread_project",),
        ("032_case_conversation_nullable",),
        ("033_customer_archived_at",),
        ("034_project_owners",),
        ("035_customer_equipment",),
        ("036_case_amount",),
        ("037_memory_owner_dedup",),
        ("038_customer_merge",),
        ("039_user_profile",),
        ("040_project_config",),
        ("041_kb_project_scope",),
        ("042_project_files",),
        ("043_document_format_docx_xlsx",),
        ("044_assistant_artifacts",),
        ("045_automation_installations",),
        ("046_automation_rule_target_content",),
        ("047_appointment_calendar_sync_cascade",),
        ("048_technician_weekly_schedule",),
        ("049_drop_automation_rule_template_event",),
        ("050_kb_chunks_cascade",),
        ("051_cases_archived_at",),
        ("052_memory_handoff",),
        ("053_panel_secrets",),
        ("054_project_files_kb_document",),
        ("055_project_folders",),
        ("056_appointment_technician_state",),
        ("057_grant_automation_installation_delete",),
        ("058_message_media",),
        ("059_memory_user_scope",),
        ("060_capture_ack_plain",),
        ("061_artifact_revisions",),
        ("062_user_nullable_refs",),
        ("063_artifact_outputs",),
        ("064_conversation_turn_count",),
        ("065_case_ficha",),
        ("066_commitments",),
        ("067_message_transcript",),
        ("068_customer_address_validation",),
        ("069_panel_sessions",),
        ("070_session_safety",),
        ("071_simulation_isolation",),
        ("072_equipment_identity",),
        ("073_equipment_mention_uniqueness",),
        ("074_notification_preferences",),
        ("075_automation_logical_removal",),
        ("076_customer_state_facts",),
        ("077_mcp_connections",),
        ("078_mcp_authorization_codes",),
        ("079_mcp_rate_events",),
        ("080_mcp_clients",),
        ("081_idle_transaction_timeout",),
        ("082_ops_heartbeats",),
        ("083_automation_activation",),
        ("084_meta_templates",),
        ("085_notification_provider_status",),
        ("086_conversation_previous",),
        ("087_notification_recipients",),
        ("088_automation_multichannel",),
        ("089_backup_owner",),
        ("090_message_recipient_phone",),
        ("091_contextual_engine_core",),
        ("092_llm_usage_events",),
    ]


def test_migration_088_adds_multichannel_policy_without_inventing_channels_or_recipients(tmp_path):
    with _scratch_migration_db(tmp_path, 87, 88) as (conn, apply_088, migrations):
        legacy_parameters = {
            "channel": "whatsapp",
            "recipient_whatsapps": ["+56911111111", "+56922222222"],
        }
        other_parameters = {
            "channel": "email",
            "recipient_emails": ["ops@example.com"],
        }
        conn.execute(
            "INSERT INTO automation_installations "
            "(recipe_id, parameters, enabled, created_by) "
            "VALUES ('mig088-whatsapp', %s::jsonb, true, 'legacy')",
            (str(legacy_parameters).replace("'", '"'),),
        )
        conn.execute(
            "INSERT INTO automation_installations "
            "(recipe_id, parameters, enabled, created_by) "
            "VALUES ('mig088-email', %s::jsonb, false, 'legacy')",
            (str(other_parameters).replace("'", '"'),),
        )
        conn.execute(
            "INSERT INTO automation_installations "
            "(recipe_id, parameters, enabled, created_by) "
            "VALUES ('mig088-incomplete', '{\"channel\": \"whatsapp\"}'::jsonb, false, 'legacy')"
        )
        recipients_before = conn.execute(
            "SELECT count(*) FROM notification_recipients"
        ).fetchone()[0]

        result = apply_088()
        assert result.returncode == 0, f"088 failed:\n{result.stdout}\n{result.stderr}"

        columns = conn.execute(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns "
            "WHERE table_name = 'automation_installations' "
            "AND column_name IN ('send_modality', 'primary_channel') "
            "ORDER BY column_name"
        ).fetchall()
        assert columns == [
            ("primary_channel", "text", "YES", None),
            ("send_modality", "text", "NO", "'single'::text"),
        ]
        rows = conn.execute(
            "SELECT recipe_id, parameters, send_modality, primary_channel "
            "FROM automation_installations ORDER BY recipe_id"
        ).fetchall()
        assert rows == [
            ("mig088-email", other_parameters, "single", None),
            ("mig088-incomplete", {"channel": "whatsapp"}, "single", None),
            ("mig088-whatsapp", legacy_parameters, "single", None),
        ]
        assert conn.execute(
            "SELECT count(*) FROM notification_recipients"
        ).fetchone()[0] == recipients_before

        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE automation_installations SET send_modality = 'broadcast' "
                "WHERE recipe_id = 'mig088-whatsapp'"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE automation_installations SET send_modality = 'fallback' "
                "WHERE recipe_id = 'mig088-whatsapp'"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE automation_installations SET primary_channel = 'whatsapp' "
                "WHERE recipe_id = 'mig088-whatsapp'"
            )
        conn.execute(
            "UPDATE automation_installations "
            "SET send_modality = 'fallback', primary_channel = 'email' "
            "WHERE recipe_id = 'mig088-whatsapp'"
        )
        rollback = "\n".join(
            line.split("-- Rollback: ", 1)[1]
            for migration in migrations
            if _migration_number(migration) == 88
            for line in migration.read_text().splitlines()
            if line.startswith("-- Rollback: ")
        )
        conn.execute(rollback)
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'automation_installations' "
            "AND column_name IN ('send_modality', 'primary_channel')"
        ).fetchone() == (0,)


def test_migration_087_creates_notification_recipients_table(migrated_db, admin_conn):
    columns = admin_conn.execute(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'notification_recipients' ORDER BY ordinal_position"
    ).fetchall()
    assert columns == [
        ("id", "bigint", "NO"),
        ("category", "text", "NO"),
        ("name", "text", "NO"),
        ("channel", "text", "NO"),
        ("value", "text", "NO"),
        ("created_at", "timestamp with time zone", "NO"),
        ("updated_at", "timestamp with time zone", "NO"),
        ("created_by", "character varying", "NO"),
        ("updated_by", "character varying", "NO"),
    ]
    admin_conn.execute(
        "DELETE FROM notification_recipients WHERE value = 'migration-087@example.test'"
    )
    try:
        row = admin_conn.execute(
            "INSERT INTO notification_recipients "
            "(category, name, channel, value, created_by, updated_by) "
            "VALUES ('emergencies', 'Guardia', 'email', 'migration-087@example.test', "
            "'migration-test', 'migration-test') "
            "RETURNING created_at IS NOT NULL, updated_at IS NOT NULL"
        ).fetchone()
        assert row == (True, True)
        with pytest.raises(psycopg.errors.UniqueViolation):
            admin_conn.execute(
                "INSERT INTO notification_recipients "
                "(category, name, channel, value, created_by, updated_by) "
                "VALUES ('emergencies', 'Duplicado', 'email', 'migration-087@example.test', "
                "'migration-test', 'migration-test')"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            admin_conn.execute(
                "INSERT INTO notification_recipients "
                "(category, name, channel, value, created_by, updated_by) "
                "VALUES ('emergencies', 'Canal inválido', 'sms', 'migration-087-sms', "
                "'migration-test', 'migration-test')"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            admin_conn.execute(
                "INSERT INTO notification_recipients "
                "(category, name, channel, value, created_by, updated_by) "
                "VALUES ('unknown', 'Categoría inválida', 'email', 'migration-087-category', "
                "'migration-test', 'migration-test')"
            )
        for category in (
            "emergencies",
            "emergency_reminders",
            "costs",
            "operational",
        ):
            admin_conn.execute(
                "INSERT INTO notification_recipients "
                "(category, name, channel, value, created_by, updated_by) "
                "VALUES (%s, 'Categoría', 'email', %s, 'migration-test', 'migration-test')",
                (category, f"migration-087-{category}@example.test"),
            )
    finally:
        admin_conn.execute(
            "DELETE FROM notification_recipients WHERE value LIKE 'migration-087%'"
        )


def test_migration_086_adds_previous_conversation_link(migrated_db, admin_conn):
    column = admin_conn.execute(
        "SELECT data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'conversations' AND column_name = 'previous_conversation_id'"
    ).fetchone()
    assert column == ("integer", "YES")
    foreign_key = admin_conn.execute(
        "SELECT c.confrelid::regclass::text FROM pg_constraint c "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
        "WHERE c.contype = 'f' AND c.conrelid = 'conversations'::regclass "
        "AND a.attname = 'previous_conversation_id'"
    ).fetchone()
    assert foreign_key == ("conversations",)


def test_migration_085_adds_provider_status_columns_and_attempt_index(migrated_db, admin_conn):
    columns = admin_conn.execute(
        "SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name IN ('notification_operations', 'notification_attempts') "
        "AND column_name IN ('provider_status', 'provider_error', 'provider_status_at') "
        "ORDER BY table_name, column_name"
    ).fetchall()
    assert columns == [
        ("notification_attempts", "provider_error", "text", "YES"),
        ("notification_attempts", "provider_status", "text", "YES"),
        ("notification_attempts", "provider_status_at", "timestamp with time zone", "YES"),
        ("notification_operations", "provider_error", "text", "YES"),
        ("notification_operations", "provider_status", "text", "YES"),
        ("notification_operations", "provider_status_at", "timestamp with time zone", "YES"),
    ]
    index = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_notification_attempts_external_id'"
    ).fetchone()
    assert index is not None
    assert "notification_attempts" in index[0]
    assert "external_id" in index[0]


def test_migration_083_backfills_activation_only_for_live_enabled_installations(tmp_path):
    with _scratch_migration_db(tmp_path, 82, 83) as (conn, apply_083, _):
        for recipe_id, enabled, removed_at, created_at, updated_at in (
            ("mig083-live-enabled", True, None, "2026-01-01T00:00:00+00", "2026-01-02T00:00:00+00"),
            ("mig083-live-disabled", False, None, "2026-01-03T00:00:00+00", "2026-01-04T00:00:00+00"),
            ("mig083-removed-enabled", True, "2026-01-05T00:00:00+00", "2026-01-06T00:00:00+00", "2026-01-07T00:00:00+00"),
        ):
            conn.execute(
                "INSERT INTO automation_installations "
                "(recipe_id, enabled, created_by, created_at, updated_at, removed_at) "
                "VALUES (%s, %s, 'migration-test', %s, %s, %s)",
                (recipe_id, enabled, created_at, updated_at, removed_at),
            )

        result = apply_083()
        assert result.returncode == 0, f"083 failed:\n{result.stdout}\n{result.stderr}"
        assert conn.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name='automation_installations' AND column_name='activated_at'"
        ).fetchone() == ("timestamp with time zone", "YES", None)
        rows = dict(conn.execute(
            "SELECT recipe_id, activated_at FROM automation_installations ORDER BY recipe_id"
        ).fetchall())
        assert rows == {
            "mig083-live-enabled": datetime(2026, 1, 2, tzinfo=timezone.utc),
            "mig083-live-disabled": None,
            "mig083-removed-enabled": None,
        }


def test_migration_060_rewrites_only_the_shipped_acknowledgement(tmp_path):
    """060 fixes the stored copy of the old default and touches nothing else."""
    with _scratch_migration_db(tmp_path, 59, 60) as (conn, apply_060, _):
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (%s, %s::jsonb), (%s, %s::jsonb)",
            (
                "reply.texts",
                '{"capture_ack": "Gracias {{nombre}}. ", "handoff": "sigue igual"}',
                "capture.preventive_keywords",
                '["mantencion"]',
            ),
        )

        result = apply_060()
        assert result.returncode == 0, f"060 failed:\n{result.stdout}\n{result.stderr}"

        texts = conn.execute("SELECT value FROM settings WHERE key='reply.texts'").fetchone()[0]
        assert texts["capture_ack"] == "Entiendo. "
        assert texts["handoff"] == "sigue igual"
        keywords = conn.execute(
            "SELECT value FROM settings WHERE key='capture.preventive_keywords'"
        ).fetchone()[0]
        assert keywords == ["mantencion"]


def test_migration_060_leaves_a_hand_edited_acknowledgement_alone(tmp_path):
    """The rewrite is guarded by the old default: a panel edit is never overwritten."""
    with _scratch_migration_db(tmp_path, 59, 60) as (conn, apply_060, _):
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (%s, %s::jsonb)",
            ("reply.texts", '{"capture_ack": "Listo {{nombre}}: "}'),
        )

        result = apply_060()
        assert result.returncode == 0, f"060 failed:\n{result.stdout}\n{result.stderr}"

        texts = conn.execute("SELECT value FROM settings WHERE key='reply.texts'").fetchone()[0]
        assert texts["capture_ack"] == "Listo {{nombre}}: "


def _seed_artifact_before_061(conn) -> int:
    """A stored artifact as it exists on the schema before 061."""
    owner = conn.execute(
        "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
        (f"artifact-root-{uuid4().hex}",),
    ).fetchone()[0]
    thread = conn.execute(
        "INSERT INTO internal_chat_threads (user_id) VALUES (%s) RETURNING id", (owner,)
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO assistant_artifacts "
        "(thread_id, filename, content_type, size, sha256, stored_path) "
        "VALUES (%s, 'informe.md', 'text/markdown', 3, 'abc', '/tmp/informe.md') RETURNING id",
        (thread,),
    ).fetchone()[0]


def test_migration_061_backfills_every_stored_artifact_as_its_own_root(tmp_path):
    """061 makes the revision chain explicit and loses no stored artifact."""
    with _scratch_migration_db(tmp_path, 60, 61) as (conn, apply_061, _):
        artifact_id = _seed_artifact_before_061(conn)

        result = apply_061()
        assert result.returncode == 0, f"061 failed:\n{result.stdout}\n{result.stderr}"

        row = conn.execute(
            "SELECT root_id, version FROM assistant_artifacts WHERE id = %s", (artifact_id,)
        ).fetchone()
        assert row == (artifact_id, 1)
        columns = conn.execute(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'assistant_artifacts' AND column_name IN ('root_id', 'version') "
            "ORDER BY column_name"
        ).fetchall()
        assert columns == [("root_id", "NO", None), ("version", "NO", "1")]


def test_migration_061_refuses_two_rows_claiming_the_same_revision(tmp_path):
    """The root/version pair is the revision identity; a duplicate never lands."""
    with _scratch_migration_db(tmp_path, 60, 61) as (conn, apply_061, _):
        artifact_id = _seed_artifact_before_061(conn)
        result = apply_061()
        assert result.returncode == 0, f"061 failed:\n{result.stdout}\n{result.stderr}"

        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO assistant_artifacts "
                "(thread_id, filename, content_type, size, sha256, stored_path, root_id, version) "
                "SELECT thread_id, filename, content_type, size, sha256, stored_path, root_id, 1 "
                "FROM assistant_artifacts WHERE id = %s",
                (artifact_id,),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO assistant_artifacts "
                "(thread_id, filename, content_type, size, sha256, stored_path, root_id, version) "
                "SELECT thread_id, filename, content_type, size, sha256, stored_path, root_id, 0 "
                "FROM assistant_artifacts WHERE id = %s",
                (artifact_id,),
            )


def test_migration_062_makes_appointment_technician_and_project_file_owner_nullable(tmp_path):
    """062 lets a deleted user's attribution be nulled instead of blocking or deleting the record."""
    with _scratch_migration_db(tmp_path, 61, 62) as (conn, apply_062, _):
        result = apply_062()
        assert result.returncode == 0, f"062 failed:\n{result.stdout}\n{result.stderr}"

        columns = conn.execute(
            "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
            "WHERE (table_name = 'appointments' AND column_name = 'technician_id') "
            "   OR (table_name = 'project_files' AND column_name = 'owner_id') "
            "ORDER BY table_name"
        ).fetchall()
        assert columns == [
            ("appointments", "technician_id", "YES"),
            ("project_files", "owner_id", "YES"),
        ]


def test_memory_dedup_index_includes_owner_and_allows_cross_owner_duplicates(migrated_db, admin_conn):
    index = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename='memories' "
        "AND indexname='uq_memories_normalized_content'"
    ).fetchone()
    assert index is not None
    assert "(owner_id, proyecto, scope, entity_id, normalized_hash)" in index[0]
    embedding = "[" + ",".join("0.1" for _ in range(384)) + "]"
    owners = [admin_conn.execute(
        "INSERT INTO users (username, password_hash) VALUES (%s, 'test') RETURNING id",
        (f"memory-dedup-{uuid4().hex}",),
    ).fetchone()[0] for _ in range(2)]
    for owner_id in owners:
        admin_conn.execute(
            "INSERT INTO memories (owner_id, proyecto, scope, entity_id, topic_key, titulo, contenido, "
            "embedding, normalized_hash, visibility) VALUES (%s, 'casa', 'agent', 'agent:casa', %s, 'fact', "
            "'same content', %s::vector, 'same-hash', 'global')",
            (owner_id, f"fact-{owner_id}", embedding),
        )


def test_internal_chat_cost_column_and_app_grants(migrated_db, admin_conn):
    """SS-3: internal cost is nullable and writable by the app role."""
    column = admin_conn.execute(
        "SELECT data_type, numeric_precision, numeric_scale, is_nullable "
        "FROM information_schema.columns WHERE table_name = 'internal_chat_messages' "
        "AND column_name = 'cost_llm'"
    ).fetchone()
    assert column == ("numeric", 12, 6, "YES")
    grants = admin_conn.execute(
        "SELECT privilege_type FROM information_schema.role_table_grants "
        "WHERE grantee = 'app' AND table_name = 'internal_chat_messages' "
        "ORDER BY privilege_type"
    ).fetchall()
    assert [privilege for (privilege,) in grants] == [
        "DELETE", "INSERT", "SELECT", "UPDATE"
    ]


def test_internal_chat_thread_title_is_nullable(migrated_db, admin_conn):
    """Chat thread titles are optional until title generation or rename."""
    column = admin_conn.execute(
        "SELECT data_type, character_maximum_length, is_nullable "
        "FROM information_schema.columns "
        "WHERE table_name = 'internal_chat_threads' AND column_name = 'title'"
    ).fetchone()
    assert column == ("character varying", 255, "YES")


def test_cases_conversation_id_is_nullable(migrated_db, admin_conn):
    """Cases created outside conversations do not require a conversation."""
    column = admin_conn.execute(
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'cases' AND column_name = 'conversation_id'"
    ).fetchone()
    assert column == ("YES",)


def test_case_amount_is_nullable_numeric_without_default(migrated_db, admin_conn):
    column = admin_conn.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
        "WHERE table_name = 'cases' AND column_name = 'amount'"
    ).fetchone()
    assert column == ("numeric", "YES", None)


def test_migration_074_adds_nullable_event_and_user_preferences_without_seeding(tmp_path):
    with _scratch_migration_db(tmp_path, 73, 74) as (conn, apply_074, _):
        user_id = conn.execute(
            "INSERT INTO users (username, password_hash) VALUES ('migration-074-user', 'test') RETURNING id"
        ).fetchone()[0]
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56907400001') RETURNING id"
        ).fetchone()[0]
        operation_id = conn.execute(
            "INSERT INTO notification_operations (recipient, channel, content, source_entity, source_id, idempotency_key, status) "
            "VALUES ('panel', 'panel', 'legacy notice', 'panel', 'legacy', 'migration-074-legacy', 'sent') RETURNING id"
        ).fetchone()[0]
        notification_id = conn.execute(
            "INSERT INTO panel_notifications (user_id, operation_id, title, content, source, status) "
            "VALUES (%s, %s, 'Legacy', 'Legacy notice', 'appointment', 'sent') RETURNING id",
            (user_id, operation_id),
        ).fetchone()[0]
        result = apply_074()
        assert result.returncode == 0, f"074 failed:\\n{result.stdout}\\n{result.stderr}"
        assert conn.execute(
            "SELECT event FROM panel_notifications WHERE id=%s", (notification_id,)
        ).fetchone() == (None,)
        assert conn.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name='panel_notifications' AND column_name='event'"
        ).fetchone() == ("character varying", "YES", None)
        assert conn.execute("SELECT count(*) FROM notification_preferences").fetchone() == (0,)
        columns = conn.execute(
            "SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name='notification_preferences' ORDER BY ordinal_position"
        ).fetchall()
        assert columns == [
            ("id", "bigint", "NO", "nextval('notification_preferences_id_seq'::regclass)"),
            ("user_id", "bigint", "NO", None),
            ("event", "character varying", "NO", None),
            ("enabled", "boolean", "NO", None),
            ("updated_at", "timestamp with time zone", "NO", "now()"),
        ]
        conn.execute(
            "INSERT INTO notification_preferences (user_id, event, enabled) VALUES (%s, 'visits.booked', false)",
            (user_id,),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO notification_preferences (user_id, event, enabled) VALUES (%s, 'visits.booked', true)",
                (user_id,),
            )


def test_migration_072_marks_existing_equipment_unverified(tmp_path):
    with _scratch_migration_db(tmp_path, 71, 72) as (conn, apply_072, _):
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56907200001') RETURNING id"
        ).fetchone()[0]
        equipment_id = conn.execute(
            "INSERT INTO customer_equipment (customer_id, equipment_type, details) "
            "VALUES (%s, 'calefont', 'legacy mention') RETURNING id",
            (customer_id,),
        ).fetchone()[0]

        result = apply_072()
        assert result.returncode == 0, f"072 failed:\\n{result.stdout}\\n{result.stderr}"
        assert conn.execute(
            "SELECT identification_status, merged_into_id, merged_by, details "
            "FROM customer_equipment WHERE id = %s", (equipment_id,)
        ).fetchone() == ("unverified", None, None, "legacy mention")
        assert conn.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name='customer_equipment' AND column_name='identification_status'"
        ).fetchone() == (None,)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE customer_equipment SET identification_status='invalid' WHERE id=%s",
                (equipment_id,),
            )


# --- tables ----------------------------------------------------------------

def test_all_tables_exist(migrated_db, admin_conn):
    """Acceptance: \\dt shows all tables (10 design tables + schema_migrations)."""
    rows = admin_conn.execute(
        """
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public'
        """
    ).fetchall()
    assert {r[0] for r in rows} == EXPECTED_TABLES


# --- uniqueness constraints ------------------------------------------------

def test_customers_phone_e164_unique(migrated_db, admin_conn):
    """customers.phone_e164 UNIQUE (design Data Model, CR-2 dedup)."""
    admin_conn.execute(
        "INSERT INTO customers (phone_e164) VALUES ('+56912345678')"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        admin_conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56912345678')"
        )


def test_customers_merge_tombstone_column(migrated_db, admin_conn):
    column = admin_conn.execute(
        "SELECT data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'customers' AND column_name = 'merged_into_customer_id'"
    ).fetchone()
    assert column == ("bigint", "YES")
    fk = admin_conn.execute(
        "SELECT ccu.table_name, ccu.column_name FROM information_schema.constraint_column_usage ccu "
        "JOIN information_schema.key_column_usage kcu ON ccu.constraint_name = kcu.constraint_name "
        "WHERE kcu.table_name = 'customers' AND kcu.column_name = 'merged_into_customer_id'"
    ).fetchone()
    assert fk == ("customers", "id")
def test_messages_wamid_partial_unique_inbound_only(migrated_db, admin_conn):
    """Partial unique index: inbound wamid dedup, outbound/other rows free (WH-5)."""
    admin_conn.execute(
        "INSERT INTO customers (phone_e164) VALUES ('+56911111111')"
    )
    customer_id = admin_conn.execute(
        "SELECT id FROM customers WHERE phone_e164 = '+56911111111'"
    ).fetchone()[0]
    admin_conn.execute(
        "INSERT INTO conversations (customer_id, wa_phone) VALUES (%s, '+56911111111')",
        (customer_id,),
    )
    conv_id = admin_conn.execute(
        "SELECT id FROM conversations WHERE customer_id = %s", (customer_id,)
    ).fetchone()[0]

    # two inbound with the same wamid -> second must be rejected
    admin_conn.execute(
        "INSERT INTO messages (conversation_id, direction, msg_type, wamid, status) "
        "VALUES (%s, 'inbound', 'text', 'wamid-dup-1', 'received')",
        (conv_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        admin_conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, wamid, status) "
            "VALUES (%s, 'inbound', 'text', 'wamid-dup-1', 'received')",
            (conv_id,),
        )

    # inbound wamid may equal an outbound wamid (partial index only guards inbound)
    admin_conn.execute(
        "INSERT INTO messages (conversation_id, direction, msg_type, wamid, status) "
        "VALUES (%s, 'outbound', 'text', 'wamid-dup-1', 'processed')",
        (conv_id,),
    )

    # outbound wamid may repeat freely (no unique constraint)
    admin_conn.execute(
        "INSERT INTO messages (conversation_id, direction, msg_type, wamid, status) "
        "VALUES (%s, 'outbound', 'text', 'wamid-out-repeat', 'processed')",
        (conv_id,),
    )
    admin_conn.execute(
        "INSERT INTO messages (conversation_id, direction, msg_type, wamid, status) "
        "VALUES (%s, 'outbound', 'text', 'wamid-out-repeat', 'processed')",
        (conv_id,),
    )


# --- pgvector / HNSW -------------------------------------------------------

def test_kb_chunks_embedding_hnsw_index(migrated_db, admin_conn):
    """HNSW index on kb_chunks.embedding with design params (KB-1)."""
    row = admin_conn.execute(
        """
        SELECT indexdef FROM pg_indexes
        WHERE tablename = 'kb_chunks' AND indexname = 'idx_kb_chunks_embedding_hnsw'
        """
    ).fetchone()
    assert row is not None, "HNSW index missing"
    indexdef = row[0]
    assert "USING hnsw" in indexdef
    assert "vector_cosine_ops" in indexdef
    # pg dumps options quoted (m='16'), so assert the value is present
    assert "m='16'" in indexdef or "m = 16" in indexdef
    assert "ef_construction='64'" in indexdef or "ef_construction = 64" in indexdef


def test_kb_chunks_accepts_384d_vector(migrated_db, admin_conn):
    """vector(384) column accepts a real embedding (pgvector extension active)."""
    admin_conn.execute(
        "INSERT INTO kb_documents (title, format, content) "
        "VALUES ('doc1', 'md', 'content')"
    )
    doc_id = admin_conn.execute(
        "SELECT id FROM kb_documents WHERE title = 'doc1'"
    ).fetchone()[0]
    embedding = "[" + ",".join("0.01" for _ in range(384)) + "]"
    admin_conn.execute(
        "INSERT INTO kb_chunks (document_id, version, chunk_index, content, embedding) "
        "VALUES (%s, 1, 0, 'chunk', %s::vector)",
        (doc_id, embedding),
    )


# --- grants (SH-5 append-only audit) ---------------------------------------

def test_app_role_audit_log_insert_and_select_only(migrated_db, app_conn):
    """App role: INSERT+SELECT on audit_log, UPDATE/DELETE denied (append-only)."""
    app_conn.execute(
        "INSERT INTO audit_log (actor, action, entity, before, after) "
        "VALUES ('test', 'settings.change', 'settings', '{}'::jsonb, '{}'::jsonb)"
    )
    count = app_conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    assert count >= 1

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute(
            "UPDATE audit_log SET after = '{}'::jsonb WHERE actor = 'test'"
        )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("DELETE FROM audit_log WHERE actor = 'test'")


def test_app_role_full_crud_on_business_tables(migrated_db, app_conn):
    """App role: full CRUD on business tables (messages, customers, settings)."""
    app_conn.execute(
        "INSERT INTO customers (phone_e164) VALUES ('+56922222222')"
    )
    app_conn.execute(
        "UPDATE customers SET name = 'Test' WHERE phone_e164 = '+56922222222'"
    )
    app_conn.execute(
        "INSERT INTO settings (key, value) VALUES ('scope_rules', '{}'::jsonb)"
    )
    app_conn.execute(
        "UPDATE settings SET value = '{\"x\": 1}'::jsonb WHERE key = 'scope_rules'"
    )
    row = app_conn.execute(
        "SELECT name FROM customers WHERE phone_e164 = '+56922222222'"
    ).fetchone()
    assert row == ("Test",)


def test_app_role_full_crud_on_customer_equipment(migrated_db, app_conn):
    app_conn.execute(
        "INSERT INTO customers (phone_e164) VALUES ('+56922222223')"
    )
    customer_id = app_conn.execute(
        "SELECT id FROM customers WHERE phone_e164 = '+56922222223'"
    ).fetchone()[0]
    app_conn.execute(
        "INSERT INTO customer_equipment (customer_id, details, identification_status) "
        "VALUES (%s, 'capture', 'pending')",
        (customer_id,),
    )
    app_conn.execute(
        "UPDATE customer_equipment SET brand = 'Bosch' WHERE customer_id = %s",
        (customer_id,),
    )
    row = app_conn.execute(
        "SELECT brand FROM customer_equipment WHERE customer_id = %s", (customer_id,)
    ).fetchone()
    assert row == ("Bosch",)
    app_conn.execute("DELETE FROM customer_equipment WHERE customer_id = %s", (customer_id,))


# --- enums ----------------------------------------------------------------

def test_enums_materialized(migrated_db, admin_conn):
    """Design enums exist as PG types with the documented labels."""
    rows = admin_conn.execute(
        "SELECT typname, enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
        "WHERE typname IN ('customer_state', 'user_role', 'conversation_state', "
        "'message_direction', 'message_status', 'document_format') "
        "ORDER BY typname, enumsortorder"
    ).fetchall()
    by_type: dict[str, list[str]] = {}
    for typname, label in rows:
        by_type.setdefault(typname, []).append(label)
    assert by_type["customer_state"] == [
        "nuevo", "contactado", "pendiente", "agendado", "en_evaluacion",
        "finalizado", "cancelado", "postventa",
    ]
    assert by_type["user_role"] == ["admin", "operador", "tecnico"]
    assert by_type["conversation_state"] == ["bot", "human", "closed"]
    assert by_type["message_direction"] == ["inbound", "outbound"]
    assert by_type["message_status"] == [
        "received", "processing", "processed", "failed",
    ]
    assert by_type["document_format"] == ["pdf", "md", "csv", "docx", "xlsx"]


def test_memory_provenance_schema(migrated_db, admin_conn):
    """Memory rows carry producer, origin, and declared visibility."""
    rows = admin_conn.execute(
        "SELECT typname, enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
        "WHERE typname IN ('memory_producer', 'memory_visibility') "
        "ORDER BY typname, enumsortorder"
    ).fetchall()
    by_type: dict[str, list[str]] = {}
    for typname, label in rows:
        by_type.setdefault(typname, []).append(label)
    assert by_type["memory_producer"] == ["user", "system", "agent", "pipeline"]
    assert by_type["memory_visibility"] == ["thread", "global"]

    columns = admin_conn.execute(
        "SELECT column_name, column_default, is_nullable, udt_name "
        "FROM information_schema.columns WHERE table_name = 'memories' "
        "AND column_name IN ('producer', 'origin_thread_id', 'visibility') "
        "ORDER BY column_name"
    ).fetchall()
    assert columns == [
        ("origin_thread_id", None, "YES", "varchar"),
        ("producer", "'system'::memory_producer", "NO", "memory_producer"),
        ("visibility", "'thread'::memory_visibility", "NO", "memory_visibility"),
    ]


# --- H2 schema/domain contracts --------------------------------------------

def test_h2_conversation_contract_columns_and_indexes(migrated_db, admin_conn):
    columns = admin_conn.execute(
        "SELECT column_name, column_default, is_nullable "
        "FROM information_schema.columns WHERE table_name = 'conversations' "
        "AND column_name IN ('responsible_id', 'version') ORDER BY column_name"
    ).fetchall()
    assert columns == [
        ("responsible_id", None, "YES"),
        ("version", "0", "NO"),
    ]
    index = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE indexname = "
        "'idx_conversations_responsible_id'"
    ).fetchone()
    assert index is not None


def test_active_conversation_partial_index(migrated_db, admin_conn):
    """CRT-4 active reads have a partial recency index."""
    row = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE indexname = "
        "'idx_conversations_active_recency'"
    ).fetchone()

    assert row is not None
    assert "last_message_at DESC" in row[0]
    assert "'bot'::conversation_state" in row[0]
    assert "'human'::conversation_state" in row[0]
    assert "last_message_at IS NOT NULL" in row[0]


def test_h2_outbound_contract_and_delivery_enum(migrated_db, admin_conn):
    media_id_column = admin_conn.execute(
        "SELECT data_type, character_maximum_length, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'messages' AND column_name = 'meta_media_id'"
    ).fetchone()
    assert media_id_column == ("character varying", 255, "YES")
    columns = admin_conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'messages' AND column_name IN "
        "('author_id', 'request_id', 'delivery_status', 'delivery_error', "
        "'delivery_attempts', 'last_attempt_at', 'delivered_at') "
        "ORDER BY column_name"
    ).fetchall()
    assert [column for (column,) in columns] == [
        "author_id", "delivered_at", "delivery_attempts", "delivery_error",
        "delivery_status", "last_attempt_at", "request_id",
    ]
    rows = admin_conn.execute(
        "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
        "WHERE t.typname = 'delivery_status' ORDER BY enumsortorder"
    ).fetchall()
    assert rows == [(label,) for label in ("pending", "sending", "sent", "failed", "unknown")]
    index = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE indexname = "
        "'uq_messages_outbound_request_id'"
    ).fetchone()
    assert index is not None
    assert "direction = 'outbound'" in index[0]


def test_h2_outbound_request_key_is_unique_only_for_outbound(migrated_db, admin_conn):
    admin_conn.execute("INSERT INTO customers (phone_e164) VALUES ('+56977778888')")
    customer_id = admin_conn.execute(
        "SELECT id FROM customers WHERE phone_e164 = '+56977778888'"
    ).fetchone()[0]
    conversation_id = admin_conn.execute(
        "INSERT INTO conversations (customer_id, wa_phone) VALUES (%s, %s) RETURNING id",
        (customer_id, "+56977778888"),
    ).fetchone()[0]
    values = (conversation_id, "outbound", "text", "request-1")
    admin_conn.execute(
        "INSERT INTO messages (conversation_id, direction, msg_type, request_id) "
        "VALUES (%s, %s, %s, %s)", values
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        admin_conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, request_id) "
            "VALUES (%s, %s, %s, %s)", values
        )
    admin_conn.execute(
        "INSERT INTO messages (conversation_id, direction, msg_type, request_id) "
        "VALUES (%s, 'inbound', 'text', %s)", (conversation_id, "request-1")
    )


# --- 091 contextual engine core -------------------------------------------

def test_migration_091_contextual_engine_core_contract(
    migrated_db, admin_conn, app_conn
):
    received_at = admin_conn.execute(
        "SELECT data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_name = 'messages' AND column_name = 'received_at'"
    ).fetchone()
    assert received_at == ("timestamp with time zone", "YES", None)
    policy_snapshot = admin_conn.execute(
        "SELECT data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_name = 'notification_operations' "
        "AND column_name = 'policy_snapshot'"
    ).fetchone()
    assert policy_snapshot == ("jsonb", "YES", None)

    def columns(table: str):
        return admin_conn.execute(
            "SELECT column_name, data_type, character_maximum_length, is_nullable, "
            "column_default FROM information_schema.columns "
            "WHERE table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()

    assert columns("notification_contexts") == [
        ("id", "bigint", None, "NO", "nextval('notification_contexts_id_seq'::regclass)"),
        ("operation_id", "bigint", None, "NO", None),
        ("customer_id", "bigint", None, "NO", None),
        ("vigencia_id", "character varying", 64, "NO", None),
        ("state", "character varying", 30, "NO", "'pending_activation'::character varying"),
        ("anchor_at", "timestamp with time zone", None, "YES", None),
        ("cap_at", "timestamp with time zone", None, "YES", None),
        ("activated_at", "timestamp with time zone", None, "YES", None),
        ("expires_at", "timestamp with time zone", None, "YES", None),
        ("invalidated_at", "timestamp with time zone", None, "YES", None),
        ("invalidation_reason", "character varying", 120, "YES", None),
        ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ("updated_at", "timestamp with time zone", None, "NO", "now()"),
    ]
    assert columns("contextual_resolutions") == [
        ("id", "bigint", None, "NO", "nextval('contextual_resolutions_id_seq'::regclass)"),
        ("message_id", "bigint", None, "NO", None),
        ("conversation_id", "bigint", None, "NO", None),
        ("customer_id", "bigint", None, "YES", None),
        ("received_at", "timestamp with time zone", None, "YES", None),
        ("evaluated_at", "timestamp with time zone", None, "NO", "now()"),
        ("decision", "character varying", 40, "NO", None),
        ("reason_code", "character varying", 80, "YES", None),
        ("evidence_type", "character varying", 40, "YES", None),
        ("matched_context_id", "bigint", None, "YES", None),
        ("details", "jsonb", None, "NO", "'{}'::jsonb"),
        ("created_at", "timestamp with time zone", None, "NO", "now()"),
    ]

    assert admin_conn.execute(
        "SELECT conname, contype FROM pg_constraint "
        "WHERE conrelid = 'notification_contexts'::regclass "
        "AND conname IN ('ck_notification_contexts_state', "
        "'uq_notification_contexts_operation_vigencia') ORDER BY conname"
    ).fetchall() == [
        ("ck_notification_contexts_state", "c"),
        ("uq_notification_contexts_operation_vigencia", "u"),
    ]
    assert admin_conn.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conname = 'uq_notification_contexts_operation_vigencia'"
    ).fetchone() == ("UNIQUE (operation_id, vigencia_id)",)
    assert admin_conn.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conname = 'uq_contextual_resolutions_message'"
    ).fetchone() == ("UNIQUE (message_id)",)

    customer_state_index = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes "
        "WHERE indexname = 'idx_notification_contexts_customer_state'"
    ).fetchone()
    assert customer_state_index is not None
    assert (
        "ON public.notification_contexts USING btree (customer_id, state)"
        in customer_state_index[0]
    )
    expires_row = admin_conn.execute(
        "SELECT pg_get_expr(i.indpred, i.indrelid), pg_get_indexdef(i.indexrelid) "
        "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = 'idx_notification_contexts_expires_at'"
    ).fetchone()
    assert expires_row is not None
    predicate, expires_indexdef = expires_row
    assert predicate == "(expires_at IS NOT NULL)"
    assert (
        "ON public.notification_contexts USING btree (expires_at)"
        in expires_indexdef
    )
    assert "WHERE (expires_at IS NOT NULL)" in expires_indexdef
    resolution_index = admin_conn.execute(
        "SELECT indexdef FROM pg_indexes "
        "WHERE indexname = 'idx_contextual_resolutions_customer_created'"
    ).fetchone()
    assert resolution_index is not None
    assert (
        "ON public.contextual_resolutions USING btree (customer_id, created_at)"
        in resolution_index[0]
    )

    foreign_keys = admin_conn.execute(
        "SELECT t.relname, a.attname, cf.relname, af.attname, c.confdeltype "
        "FROM pg_constraint c "
        "JOIN pg_class t ON t.oid = c.conrelid "
        "JOIN pg_class cf ON cf.oid = c.confrelid "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
        "JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = c.confkey[1] "
        "WHERE c.contype = 'f' "
        "AND t.relname IN ('notification_contexts', 'contextual_resolutions') "
        "ORDER BY t.relname, a.attname"
    ).fetchall()
    assert foreign_keys == [
        ("contextual_resolutions", "conversation_id", "conversations", "id", "c"),
        ("contextual_resolutions", "customer_id", "customers", "id", "a"),
        ("contextual_resolutions", "matched_context_id", "notification_contexts", "id", "n"),
        ("contextual_resolutions", "message_id", "messages", "id", "c"),
        ("notification_contexts", "customer_id", "customers", "id", "a"),
        ("notification_contexts", "operation_id", "notification_operations", "id", "c"),
    ]

    for table in ("notification_contexts", "contextual_resolutions"):
        assert app_conn.execute(
            "SELECT has_table_privilege('app', %s, 'SELECT'), "
            "has_table_privilege('app', %s, 'INSERT'), "
            "has_table_privilege('app', %s, 'UPDATE'), "
            "has_table_privilege('app', %s, 'DELETE')",
            (table, table, table, table),
        ).fetchone() == (True, True, True, True)
    for sequence in ("notification_contexts_id_seq", "contextual_resolutions_id_seq"):
        assert app_conn.execute(
            "SELECT has_sequence_privilege('app', %s, 'USAGE'), "
            "has_sequence_privilege('app', %s, 'SELECT')",
            (sequence, sequence),
        ).fetchone() == (True, True)

    conn = psycopg.connect(ADMIN_DB_URL)
    try:
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56909100001') RETURNING id"
        ).fetchone()[0]
        conversation_id = conn.execute(
            "INSERT INTO conversations (customer_id, wa_phone) "
            "VALUES (%s, '+56909100001') RETURNING id",
            (customer_id,),
        ).fetchone()[0]
        message_id = conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, status) "
            "VALUES (%s, 'inbound', 'text', 'received') RETURNING id",
            (conversation_id,),
        ).fetchone()[0]
        operation_id = conn.execute(
            "INSERT INTO notification_operations "
            "(recipient, channel, content, source_entity, source_id, idempotency_key) "
            "VALUES ('+56909100001', 'whatsapp', 'contract', 'customer', %s, "
            "'mig091-contract') RETURNING id",
            (str(customer_id),),
        ).fetchone()[0]

        for state in (
            "pending_activation",
            "active",
            "expired",
            "invalidated",
            "cancelled",
        ):
            conn.execute(
                "INSERT INTO notification_contexts "
                "(operation_id, customer_id, vigencia_id, state) "
                "VALUES (%s, %s, %s, %s)",
                (operation_id, customer_id, f"state_{state}", state),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute(
                    "INSERT INTO notification_contexts "
                    "(operation_id, customer_id, vigencia_id, state) "
                    "VALUES (%s, %s, 'state_invalid', 'unknown')",
                    (operation_id, customer_id),
                )
        with pytest.raises(psycopg.errors.UniqueViolation):
            with conn.transaction():
                conn.execute(
                    "INSERT INTO notification_contexts "
                    "(operation_id, customer_id, vigencia_id) "
                    "VALUES (%s, %s, 'state_active')",
                    (operation_id, customer_id),
                )
        default_context = conn.execute(
            "INSERT INTO notification_contexts "
            "(operation_id, customer_id, vigencia_id) "
            "VALUES (%s, %s, 'defaults') "
            "RETURNING state, anchor_at, invalidated_at, invalidation_reason, "
            "created_at IS NOT NULL, updated_at IS NOT NULL",
            (operation_id, customer_id),
        ).fetchone()
        assert default_context == (
            "pending_activation",
            None,
            None,
            None,
            True,
            True,
        )
        matched_context_id = conn.execute(
            "SELECT id FROM notification_contexts "
            "WHERE operation_id = %s AND vigencia_id = 'defaults'",
            (operation_id,),
        ).fetchone()[0]
        resolution = conn.execute(
            "INSERT INTO contextual_resolutions "
            "(message_id, conversation_id, decision, matched_context_id) "
            "VALUES (%s, %s, 'no_context', %s) "
            "RETURNING details, received_at, evaluated_at IS NOT NULL, "
            "created_at IS NOT NULL",
            (message_id, conversation_id, matched_context_id),
        ).fetchone()
        assert resolution == ({}, None, True, True)
        with pytest.raises(psycopg.errors.UniqueViolation):
            with conn.transaction():
                conn.execute(
                    "INSERT INTO contextual_resolutions "
                    "(message_id, conversation_id, decision) "
                    "VALUES (%s, %s, 'no_context')",
                    (message_id, conversation_id),
                )
    finally:
        conn.rollback()
        conn.close()


def test_migration_091_is_additive_over_v90(tmp_path):
    with _scratch_migration_db(tmp_path, 90, 91) as (conn, apply_091, _):
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56909100002') RETURNING id"
        ).fetchone()[0]
        conversation_id = conn.execute(
            "INSERT INTO conversations (customer_id, wa_phone) "
            "VALUES (%s, '+56909100002') RETURNING id",
            (customer_id,),
        ).fetchone()[0]
        message_id = conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, text, status) "
            "VALUES (%s, 'inbound', 'text', 'legacy', 'received') RETURNING id",
            (conversation_id,),
        ).fetchone()[0]
        operation_id = conn.execute(
            "INSERT INTO notification_operations "
            "(recipient, channel, content, source_entity, source_id, idempotency_key) "
            "VALUES ('+56909100002', 'whatsapp', 'legacy', 'customer', %s, "
            "'mig091-legacy') RETURNING id",
            (str(customer_id),),
        ).fetchone()[0]

        result = apply_091()
        assert result.returncode == 0, (
            f"091 failed:\nstdout={result.stdout}\nstderr={result.stderr}"
        )
        assert conn.execute(
            "SELECT text, received_at FROM messages WHERE id = %s", (message_id,)
        ).fetchone() == ("legacy", None)
        assert conn.execute(
            "SELECT content, policy_snapshot FROM notification_operations WHERE id = %s",
            (operation_id,),
        ).fetchone() == ("legacy", None)
        assert conn.execute("SELECT count(*) FROM messages").fetchone() == (1,)
        assert conn.execute(
            "SELECT count(*) FROM notification_operations"
        ).fetchone() == (1,)
        assert conn.execute(
            "SELECT count(*) FROM notification_contexts"
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT count(*) FROM contextual_resolutions"
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
        ).fetchone() == ("091_contextual_engine_core",)


def test_migration_numbers_unique():
    """F4.1 S15: no two migrations may share the same numeric prefix."""
    from pathlib import Path

    numbers = sorted(p.name.split("_", 1)[0] for p in Path("db/migrations").glob("*.sql"))
    assert len(numbers) == len(set(numbers)), numbers
