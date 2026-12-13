from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.main as m
from app.main import app

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"


@pytest.fixture(scope="session", autouse=True)
def schema() -> None:
    """Build the schema once per session (the models are the source of truth)."""
    m.Base.metadata.drop_all(m.engine)
    m.Base.metadata.create_all(m.engine)


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    with m.engine.begin() as conn:
        conn.execute(text("TRUNCATE content_risk_flags, podcast_episode RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def episode(client: TestClient) -> str:
    response = client.post("/api/admin/podcast/episodes", params={"slug": "ep-fictional"})
    assert response.status_code == 201
    return str(response.json()["id"])


def sample_flags() -> dict[str, Any]:
    return json.loads((SAMPLES / "risk-flags-sample.json").read_text(encoding="utf-8"))


def import_sample(client: TestClient, episode_id: str) -> dict[str, Any]:
    response = client.post(f"/api/admin/podcast/episodes/{episode_id}/risk-flags", json=sample_flags())
    assert response.status_code == 200, response.text
    return dict(response.json())


def flag_ids(client: TestClient, episode_id: str) -> list[str]:
    items = client.get(f"/api/admin/podcast/episodes/{episode_id}/risk-flags").json()["items"]
    return [str(item["id"]) for item in items]
