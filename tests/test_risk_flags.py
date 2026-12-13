"""Acceptance-criteria tests (1:1 with the four AC lines of S6-POD-009)."""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import ROOT, flag_ids, import_sample, sample_flags


def test_ac1_duplicate_import_keeps_record_count(client: TestClient, episode: str) -> None:
    """AC1: importing the same batch twice must not add records."""
    first = import_sample(client, episode)
    assert first == {"inserted": 3, "skipped": 0, "total": 3}

    second = import_sample(client, episode)
    assert second == {"inserted": 0, "skipped": 3, "total": 3}

    listed = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()
    assert listed["count"] == 3
    assert len({item["id"] for item in listed["items"]}) == 3


def test_ac1_partial_retry_only_adds_new_flags(client: TestClient, episode: str) -> None:
    """AC1 edge: a retry that adds one new flag inserts exactly that one."""
    import_sample(client, episode)
    extended = sample_flags()
    extended["flags"].append(
        {
            "source": "staff",
            "risk_type": "other",
            "start_sec": 200,
            "end_sec": 205,
            "transcript_excerpt": "员工手动补充的待复核片段（虚构）。",
        }
    )
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=extended)
    assert response.json() == {"inserted": 1, "skipped": 3, "total": 4}


def test_ac2_authorized_without_authorization_returns_422(client: TestClient, episode: str) -> None:
    """AC2: authorized requires an authorization record."""
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]

    response = client.patch(f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "authorized"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "AUTHORIZATION_REQUIRED"

    # A blank string is not an authorization record either (422 from schema).
    blank = client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "authorized", "authorization_id": ""},
    )
    assert blank.status_code == 422

    authorization_id = str(uuid.uuid4())
    ok = client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={
            "status": "authorized",
            "authorization_id": authorization_id,
            "resolution_note": "已补授权书",
        },
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "authorized"
    assert body["authorization_id"] == authorization_id


def test_ac3_open_flag_blocks_authorization_gate(client: TestClient, episode: str) -> None:
    """AC3: the gate is blocked while any flag is open, and opens at zero open flags."""
    import_sample(client, episode)

    gate = client.get(f"/api/admin/podcast/episodes/{episode}/authorization-gate").json()
    assert gate["passed"] is False
    assert gate["open_count"] == 3
    assert gate["counts"]["open"] == 3

    items = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["items"]
    for index, item in enumerate(items):
        if index == 0:
            response = client.patch(
                f"/api/admin/podcast/risk-flags/{item['id']}",
                json={"status": "removed", "resolution_note": "剪辑中删除"},
            )
        elif index == 1:
            response = client.patch(
                f"/api/admin/podcast/risk-flags/{item['id']}",
                json={"status": "authorized", "authorization_id": str(uuid.uuid4())},
            )
        else:
            response = client.patch(
                f"/api/admin/podcast/risk-flags/{item['id']}",
                json={"status": "false_positive", "resolution_note": "已是公开信息"},
            )
        assert response.status_code == 200

    gate = client.get(f"/api/admin/podcast/episodes/{episode}/authorization-gate").json()
    assert gate["passed"] is True
    assert gate["open_count"] == 0
    assert gate["counts"] == {"authorized": 1, "false_positive": 1, "open": 0, "removed": 1}


def test_ac4_samples_are_fictional_and_declared(client: TestClient) -> None:
    """AC4: samples are fictional and the README declares it."""
    transcript = (ROOT / "samples" / "episode-sample.md").read_text(encoding="utf-8")
    assert "虚构" in transcript
    assert "某公司（虚构）" in transcript

    raw = (ROOT / "samples" / "risk-flags-sample.json").read_text(encoding="utf-8")
    assert "虚构" in raw

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "虚构" in readme
    assert "fictional" in readme.lower()


def test_samples_cover_every_risk_type_and_source() -> None:
    """Sample flags use only the four allowed risk types and both sources."""
    from app.main import RISK_TYPES, SOURCES

    flags = sample_flags()["flags"]
    assert {item["risk_type"] for item in flags} <= RISK_TYPES
    assert {item["source"] for item in flags} == SOURCES
    assert all(0 <= (item.get("ai_confidence") or 0) <= 1 for item in flags)

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for risk_type in RISK_TYPES:
        assert risk_type in readme


def test_readme_documents_endpoints_and_run_steps() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for path in (
        "/api/admin/podcast/episodes/{id}/risk-flags",
        "/api/admin/podcast/risk-flags/{flag_id}",
        "/api/admin/podcast/episodes/{id}/authorization-gate",
    ):
        assert path in readme
    assert "scripts/test.sh" in readme


def test_repository_contains_migration_docs_and_tests() -> None:
    for relative in (
        "migrations/versions/0001_initial.py",
        "docs/reproduce.md",
        "docs/test-results.txt",
        ".github/workflows/ci.yml",
    ):
        assert Path(ROOT / relative).is_file(), relative
