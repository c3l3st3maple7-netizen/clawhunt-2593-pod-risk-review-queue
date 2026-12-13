"""Adversarial QA: concurrency, tenant scope, 500-leak and data-loss paths."""
from __future__ import annotations

import json
import threading
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.main as m
from tests.conftest import flag_ids, import_sample, sample_flags

OTHER_ORG = "33333333-3333-4333-8333-333333333333"


def test_concurrent_import_is_idempotent(episode: str) -> None:
    """Six parallel retries of the same batch must still leave exactly three rows."""
    batch = sample_flags()
    barrier = threading.Barrier(6)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            with TestClient(m.app) as client:
                barrier.wait(timeout=10)
                response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=batch)
                results.append(response.json())
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors, errors
    assert len(results) == 6
    with m.engine.connect() as conn:
        rows = conn.execute(
            text("SELECT count(*) FROM content_risk_flags WHERE episode_id = :episode"),
            {"episode": episode},
        ).scalar_one()
    assert int(rows) == 3
    assert sum(int(item["inserted"]) for item in results) == 3
    assert all(item["total"] == 3 for item in results)


def test_duplicate_rows_inside_one_batch_are_skipped(client: TestClient, episode: str) -> None:
    flag = sample_flags()["flags"][0]
    payload = {"flags": [flag, dict(flag, transcript_excerpt="同键不同摘录（虚构）")]}
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=payload)
    assert response.json() == {"inserted": 1, "skipped": 1, "total": 1}
    items = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["items"]
    assert items[0]["transcript_excerpt"] == flag["transcript_excerpt"]


def test_batch_is_atomic_when_a_later_item_is_invalid(client: TestClient, episode: str) -> None:
    payload = sample_flags()
    payload["flags"][2]["risk_type"] = "made_up_type"
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "RISK_TYPE_INVALID"
    assert response.json()["detail"]["index"] == 2
    listed = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()
    assert listed["count"] == 0


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        ({"source": "partner"}, "SOURCE_INVALID"),
        ({"risk_type": "unknown"}, "RISK_TYPE_INVALID"),
        ({"start_sec": 90, "end_sec": 80}, "SEC_RANGE_INVALID"),
    ],
)
def test_import_rejects_invalid_enum_and_range(
    client: TestClient, episode: str, mutation: dict[str, Any], code: str
) -> None:
    flag = dict(sample_flags()["flags"][0])
    flag.update(mutation)
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json={"flags": [flag]})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code
    assert response.json()["detail"]["index"] == 0


@pytest.mark.parametrize(
    "flag",
    [
        {"source": "ai", "risk_type": "other", "start_sec": -1, "end_sec": 5, "transcript_excerpt": "x"},
        {"source": "ai", "risk_type": "other", "start_sec": 0, "end_sec": 5, "transcript_excerpt": ""},
        {
            "source": "ai",
            "risk_type": "other",
            "start_sec": 0,
            "end_sec": 5,
            "transcript_excerpt": "x",
            "ai_confidence": 1.5,
        },
        {
            "source": "ai",
            "risk_type": "other",
            "start_sec": 0,
            "end_sec": 5,
            "transcript_excerpt": "x" * 501,
        },
        {
            "source": "ai",
            "risk_type": "other",
            "start_sec": 0,
            "end_sec": 5,
            "transcript_excerpt": "x",
            "status": "removed",
        },
    ],
)
def test_import_schema_validation(client: TestClient, episode: str, flag: dict[str, Any]) -> None:
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json={"flags": [flag]})
    assert response.status_code == 422


def test_empty_batch_is_rejected(client: TestClient, episode: str) -> None:
    assert client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json={"flags": []}).status_code == 422


@pytest.mark.parametrize("method", ["get", "post"])
def test_unknown_episode_is_404(client: TestClient, method: str) -> None:
    path = f"/api/admin/podcast/episodes/{uuid.uuid4()}/risk-flags"
    response = client.get(path) if method == "get" else client.post(path, json=sample_flags())
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "EPISODE_NOT_FOUND"


def test_gate_on_unknown_episode_is_404_not_a_pass(client: TestClient) -> None:
    """A missing episode must never report a passing authorization gate."""
    response = client.get(f"/api/admin/podcast/episodes/{uuid.uuid4()}/authorization-gate")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "EPISODE_NOT_FOUND"


def test_soft_deleted_episode_is_hidden(client: TestClient, episode: str) -> None:
    with m.engine.begin() as conn:
        conn.execute(text("UPDATE podcast_episode SET deleted_at = now() WHERE id = :id"), {"id": episode})
    assert client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").status_code == 404
    assert client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=sample_flags()).status_code == 404
    assert client.get(f"/api/admin/podcast/episodes/{episode}/authorization-gate").status_code == 404


def test_tenant_mismatch_is_hidden_everywhere(client: TestClient, episode: str) -> None:
    header = {"X-Org-Id": OTHER_ORG}
    assert client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags", headers=header).status_code == 404
    assert client.post(
        f"/api/admin/podcast/episodes/{episode}/risk-flags", json=sample_flags(), headers=header
    ).status_code == 404
    assert client.get(
        f"/api/admin/podcast/episodes/{episode}/authorization-gate", headers=header
    ).status_code == 404

    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    assert client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "removed"}, headers=header
    ).status_code == 404


def test_tenant_header_creates_isolated_episode(client: TestClient) -> None:
    header = {"X-Org-Id": OTHER_ORG}
    created = client.post("/api/admin/podcast/episodes", params={"slug": "ep-other"}, headers=header)
    assert created.status_code == 201
    other_episode = created.json()["id"]
    assert created.json()["org_id"] == OTHER_ORG

    # Visible to its own tenant, invisible to the default tenant.
    assert client.get(f"/api/admin/podcast/episodes/{other_episode}/risk-flags", headers=header).status_code == 200
    assert client.get(f"/api/admin/podcast/episodes/{other_episode}/risk-flags").status_code == 404


def test_patch_unknown_or_soft_deleted_flag_is_404(client: TestClient, episode: str) -> None:
    assert client.patch(f"/api/admin/podcast/risk-flags/{uuid.uuid4()}", json={"status": "removed"}).status_code == 404

    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    with m.engine.begin() as conn:
        conn.execute(text("UPDATE content_risk_flags SET deleted_at = now() WHERE id = :id"), {"id": flag_id})
    response = client.patch(f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "removed"})
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "FLAG_NOT_FOUND"


def test_patch_invalid_status_and_bad_uuid(client: TestClient, episode: str) -> None:
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    response = client.patch(f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "closed"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "STATUS_INVALID"
    assert client.patch("/api/admin/podcast/risk-flags/not-a-uuid", json={"status": "removed"}).status_code == 422


def test_false_positive_note_rules(client: TestClient, episode: str) -> None:
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    for note in (None, "   "):
        response = client.patch(
            f"/api/admin/podcast/risk-flags/{flag_id}",
            json={"status": "false_positive", "resolution_note": note},
        )
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "NOTE_REQUIRED"
    ok = client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "false_positive", "resolution_note": "公开报道已披露（虚构样例）"},
    )
    assert ok.status_code == 200
    assert ok.json()["resolution_note"] == "公开报道已披露（虚构样例）"


def test_overlong_note_is_422_not_500(client: TestClient, episode: str) -> None:
    """A 1,200-character note used to reach VARCHAR(500) and surface as HTTP 500."""
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    response = client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "removed", "resolution_note": "x" * 1200},
    )
    assert response.status_code == 422


def test_authorization_reference_survives_later_resolution(client: TestClient, episode: str) -> None:
    """Marking an authorized flag removed later must not erase the authorization link."""
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    authorization_id = str(uuid.uuid4())
    assert client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "authorized", "authorization_id": authorization_id},
    ).status_code == 200
    later = client.patch(f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "removed"})
    assert later.status_code == 200
    assert later.json()["authorization_id"] == authorization_id
    assert later.json()["status"] == "removed"


def test_resolution_metadata_and_reopen(client: TestClient, episode: str) -> None:
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    resolved = client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "removed", "resolution_note": "剪辑中删除"},
        headers={"X-Staff-Id": "editor-07"},
    ).json()
    assert resolved["resolved_by"] == "editor-07"
    assert resolved["resolved_at"] is not None

    reopened = client.patch(f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "open"}).json()
    assert reopened["status"] == "open"
    assert reopened["resolved_by"] is None
    assert reopened["resolved_at"] is None
    assert client.get(f"/api/admin/podcast/episodes/{episode}/authorization-gate").json()["open_count"] == 3


def test_soft_deleted_flag_is_excluded_from_list_gate_and_total(client: TestClient, episode: str) -> None:
    """The import counter and the list/gate must agree after a flag is soft-deleted."""
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    with m.engine.begin() as conn:
        conn.execute(text("UPDATE content_risk_flags SET deleted_at = now() WHERE id = :id"), {"id": flag_id})

    assert client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["count"] == 2
    gate = client.get(f"/api/admin/podcast/episodes/{episode}/authorization-gate").json()
    assert gate["open_count"] == 2
    assert gate["counts"]["open"] == 2
    retried = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=sample_flags()).json()
    # The deleted key is free again: one flag is re-created, two are skipped.
    assert retried == {"inserted": 1, "skipped": 2, "total": 3}


def test_list_filter_and_ordering(client: TestClient, episode: str) -> None:
    import_sample(client, episode)
    items = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["items"]
    assert [item["start_sec"] for item in items] == sorted(item["start_sec"] for item in items)

    flag_id = items[0]["id"]
    client.patch(f"/api/admin/podcast/risk-flags/{flag_id}", json={"status": "removed"})
    only_removed = client.get(
        f"/api/admin/podcast/episodes/{episode}/risk-flags", params={"status": "removed"}
    ).json()
    assert only_removed["count"] == 1
    assert only_removed["items"][0]["id"] == flag_id

    bad_status = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags", params={"status": "closed"})
    assert bad_status.status_code == 422
    assert bad_status.json()["detail"]["code"] == "STATUS_INVALID"


def test_ai_flags_are_queued_open_and_never_removed_automatically(client: TestClient, episode: str) -> None:
    """AI output only enters the queue: nothing resolves a flag on import."""
    import_sample(client, episode)
    items = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["items"]
    ai_items = [item for item in items if item["source"] == "ai"]
    assert ai_items and all(item["status"] == "open" for item in ai_items)


def test_no_money_fields_are_computed() -> None:
    """The order forbids AI-side money calculation; the model has no amount column."""
    columns = set(m.RiskFlag.__table__.columns.keys())
    assert not columns & {"amount", "amount_cents", "price", "fee", "payout"}


def test_payload_sizes_are_bounded(client: TestClient, episode: str) -> None:
    flags = sample_flags()["flags"]
    payload = {"flags": [dict(flags[0], start_sec=index) for index in range(201)]}
    assert client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json=payload).status_code == 422


def test_seconds_beyond_int32_are_422_not_500(client: TestClient, episode: str) -> None:
    """A value past the PostgreSQL INTEGER ceiling used to surface as HTTP 500."""
    flag = dict(sample_flags()["flags"][0], end_sec=2**31 + 10)
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json={"flags": [flag]})
    assert response.status_code == 422
    assert client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["count"] == 0


def test_whitespace_only_excerpt_is_rejected(client: TestClient, episode: str) -> None:
    flag = dict(sample_flags()["flags"][0], transcript_excerpt="   ")
    response = client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags", json={"flags": [flag]})
    assert response.status_code == 422


def test_reimport_keeps_staff_resolution(client: TestClient, episode: str) -> None:
    """A re-run of the AI draft must not reopen or overwrite a resolved flag."""
    import_sample(client, episode)
    flag_id = flag_ids(client, episode)[0]
    authorization_id = str(uuid.uuid4())
    client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "authorized", "authorization_id": authorization_id},
    )
    assert import_sample(client, episode) == {"inserted": 0, "skipped": 3, "total": 3}
    items = client.get(f"/api/admin/podcast/episodes/{episode}/risk-flags").json()["items"]
    kept = next(item for item in items if item["id"] == flag_id)
    assert kept["status"] == "authorized"
    assert kept["authorization_id"] == authorization_id


def test_healthz(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


def test_json_body_is_required(client: TestClient, episode: str) -> None:
    assert client.post(f"/api/admin/podcast/episodes/{episode}/risk-flags").status_code == 422


def test_import_response_shape_is_stable(client: TestClient, episode: str) -> None:
    body = import_sample(client, episode)
    assert set(body) == {"inserted", "skipped", "total"}
    json.dumps(body)
