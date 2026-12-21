"""Independent F7 verifier probes (S1-S3): pin the acceptance artifacts to the repo.

S1 — the F0-F6 audit keeps the spec counts/verdicts and every cited path/test exists.
S2 — the local E2E test keeps both flows, mocked providers and the observed null param.
S3 — the rollout runbook keeps its claims aligned with migrations, compose, settings.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
AUDIT = ROOT / "odd/acceptance/automatizaciones-f0-f6.md"
ACTA = ROOT / "odd/acceptance/automatizaciones-f0-f6-e2e.md"
E2E = ROOT / "tests/integration/test_acceptance_automatizaciones_e2e.py"
RUNBOOK = ROOT / "docs/ops.md"


def _section(text, start, end):
    return text[text.index(start):text.index(end)]


def test_s1_audit_counts_match_specs_and_citations_exist():
    t = AUDIT.read_text()
    per = {}
    cur = None
    for line in t.splitlines():
        m = re.match(r"^## ((?:F\d|Advisories).*)", line)
        if m:
            cur = m.group(1)
            per[cur] = []
            continue
        if cur and re.match(r"^\| S\d+", line):
            per[cur].append(line)
    expected = [10, 22, 22, 10, 7, 5, 7, 6]
    assert [len(v) for v in per.values()] == expected
    assert sum(expected) == 89
    verdicts = [r.rstrip("|").split("|")[-1].strip() for rows in per.values() for r in rows]
    assert sum(v.startswith("MET") for v in verdicts) == 87
    assert sum(v == "PARTIAL" for v in verdicts) == 2
    partial = [
        (sec.split()[0], re.match(r"\| (S\d+)", r).group(1))
        for sec, rows in per.items()
        for r in rows
        if r.rstrip("|").split("|")[-1].strip() == "PARTIAL"
    ]
    assert partial == [("F1", "S12"), ("F2", "S19")]
    for rows in per.values():
        for r in rows:
            for path, fn in re.findall(r"`((?:tests|web)/[^`]+?\.(?:py|tsx|ts))::([^`]+)`", r):
                assert (ROOT / path).exists(), path
                assert fn.strip() in (ROOT / path).read_text(), f"{path}::{fn}"
            for path in re.findall(
                r"`((?:app|web|tests|db|docs|odd|infra|scripts)/[A-Za-z0-9_./-]+\.(?:py|tsx|ts|md|sql|sh|yml))(?::[\d-]+)?`",
                r,
            ):
                assert (ROOT / path).exists(), path


def test_s1_partials_are_consistent_with_repo_state():
    endpoint = (ROOT / "app/panel/api/routes/notifications.py").read_text()
    fn = endpoint[endpoint.index("def send_test_notification"):endpoint.index("def retry_notification_operation")]
    gaps = _section(AUDIT.read_text(), "## Gaps", "## Follow-ups")
    if "allowlist" not in fn and "authorized" not in fn:
        assert "F2 S19" in gaps and "PARTIAL" in gaps
    log = (ROOT / "odd/tasks/automatizaciones-ciclo-seguro.md").read_text()
    l3 = log[log.index("- **L3**"):]
    resolutions = _section(AUDIT.read_text(), "## Resoluciones F8", "## Follow-ups")
    assert "F1 S12" in gaps
    assert "reproducción posterior" in l3 and "no se encontró" in l3
    assert "G1 — F1 S12" in resolutions and "G2 — F2 S19" in resolutions


def test_s2_e2e_artifacts_mocks_and_observed_null_param():
    src = E2E.read_text()
    for name in ("test_automation_delivery_e2e_f0_to_f5", "test_operator_and_chat_continuity_e2e_f6"):
        assert f"def {name}(" in src
    for token in (
        "mock_openai_chat",
        "mock_meta_send",
        "post_message",
        "worker.run_cycle",
        "sweep.run",
        "notification-operations",
        '["sin nombre", "+56977770001"]',
    ):
        assert token in src
    assert "smtplib" not in src and "send_email" not in src
    acta = ACTA.read_text()
    assert "2 passed" in acta and E2E.name in acta


def test_s3_runbook_matches_repo_claims():
    t = RUNBOOK.read_text()
    sec = _section(t, "### 2.8.10", "### 2.9 Release record")
    assert "Nada de lo que sigue se ha ejecutado" in " ".join(sec.split())
    for name in ("084_meta_templates.sql", "085_notification_provider_status.sql", "086_conversation_previous.sql"):
        body = (ROOT / "db/migrations" / name).read_text()
        assert "Rollback:" in body
    compose = (ROOT / "infra/docker-compose.yml").read_text() + (ROOT / "infra/docker-compose.prod.yml").read_text()
    assert "META_ACCESS_TOKEN" in compose and "META_PHONE_NUMBER_ID" in compose
    if "META_WABA_ID" not in compose or "META_TEMPLATES_ACCESS_TOKEN" not in compose:
        assert "META_WABA_ID" in sec and "META_TEMPLATES_ACCESS_TOKEN" in sec
    settings = (ROOT / "app/services/settings.py").read_text()
    defaults = set(re.findall(r'"(notify\.[a-z_]+_template_name)"', settings))
    assert set(re.findall(r"`(notify\.[a-z_]+_template_name)`", sec)) == defaults
    assert "DEFAULT_STALE_SECONDS = 900" in (ROOT / "app/services/ops_health.py").read_text()
    assert "case_new_request" in (ROOT / "docs/meta-templates.md").read_text()
    cron = (ROOT / "infra/cron/install-lumat-crons.sh").read_text()
    for mod in ("app.ops.sweep", "app.ops.worker", "app.ops.transcribe"):
        assert mod in cron
