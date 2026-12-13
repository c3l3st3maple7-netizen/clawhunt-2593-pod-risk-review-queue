"""S6-POD-009: content risk flag review queue for podcast transcripts.

Business rules (from the work order):
* AI drafts only ever land in this review queue. Nothing here sends content
  out, edits a transcript, or deletes a published episode.
* Idempotency key for imports is ``episode_id + source + start_sec + risk_type``
  and is enforced by a partial unique index, so retries and concurrent
  imports cannot create duplicate flags.
* ``authorized`` requires an authorization record; ``false_positive`` requires
  a resolution note; the authorization gate is blocked while any flag is open.
* No money is computed anywhere in this module.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    create_engine,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

DEFAULT_URL = "postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55640/qa_2593"
ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
RISK_TYPES = {"third_party_info", "undisclosed_business_data", "unauthorized_brand", "other"}
SOURCES = {"ai", "staff"}
STATUSES = {"open", "removed", "authorized", "false_positive"}
MAX_SEC = 2_147_483_647  # PostgreSQL INTEGER ceiling; keeps bad input a 422, not a 500

OrgId = Annotated[uuid.UUID, Header(alias="X-Org-Id")]
SiteId = Annotated[uuid.UUID, Header(alias="X-Site-Id")]
StaffId = Annotated[str, Header(alias="X-Staff-Id", max_length=64)]


class Base(DeclarativeBase):
    pass


engine = create_engine(os.environ.get("DATABASE_URL", DEFAULT_URL), pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


class Episode(Base):
    __tablename__ = "podcast_episode"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="published")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_podcast_episode_org_slug", "org_id", "slug"),)


class RiskFlag(Base):
    __tablename__ = "content_risk_flags"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    episode_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("podcast_episode.id"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    risk_type: Mapped[str] = mapped_column(String(40), nullable=False)
    start_sec: Mapped[int] = mapped_column(Integer, nullable=False)
    end_sec: Mapped[int] = mapped_column(Integer, nullable=False)
    transcript_excerpt: Mapped[str] = mapped_column(String(500), nullable=False)
    ai_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")
    resolution_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    authorization_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "uq_content_risk_flags_idempotency",
            "episode_id",
            "source",
            "start_sec",
            "risk_type",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_content_risk_flags_episode_status", "episode_id", "status"),
    )


class FlagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    risk_type: str
    start_sec: int = Field(ge=0, le=MAX_SEC)
    end_sec: int = Field(ge=0, le=MAX_SEC)
    transcript_excerpt: str = Field(min_length=1, max_length=500)
    ai_confidence: float | None = Field(default=None, ge=0, le=1)

    @field_validator("transcript_excerpt")
    @classmethod
    def excerpt_must_have_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("transcript_excerpt must contain text")
        return text


class ImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flags: list[FlagIn] = Field(min_length=1, max_length=200)


class FlagPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    resolution_note: str | None = Field(default=None, max_length=500)
    authorization_id: uuid.UUID | None = None


app = FastAPI(title="poc-2593 risk flag queue")


def bad(code: str, status: int = 422, **extra: Any) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


def live_episode(session: Session, episode_id: uuid.UUID, org_id: uuid.UUID) -> Episode:
    """Fetch an episode inside the caller's tenant, hiding other tenants as 404."""
    episode = session.get(Episode, episode_id)
    if episode is None or episode.deleted_at is not None or episode.org_id != org_id:
        raise bad("EPISODE_NOT_FOUND", 404)
    return episode


def live_flag(session: Session, flag_id: uuid.UUID, org_id: uuid.UUID) -> RiskFlag:
    flag = session.get(RiskFlag, flag_id)
    if flag is None or flag.deleted_at is not None or flag.org_id != org_id:
        raise bad("FLAG_NOT_FOUND", 404)
    return flag


def serialize_flag(flag: RiskFlag) -> dict[str, Any]:
    return {
        "id": str(flag.id),
        "episode_id": str(flag.episode_id),
        "source": flag.source,
        "risk_type": flag.risk_type,
        "start_sec": flag.start_sec,
        "end_sec": flag.end_sec,
        "transcript_excerpt": flag.transcript_excerpt,
        "ai_confidence": flag.ai_confidence,
        "status": flag.status,
        "resolution_note": flag.resolution_note,
        "authorization_id": str(flag.authorization_id) if flag.authorization_id else None,
        "resolved_by": flag.resolved_by,
        "resolved_at": flag.resolved_at.isoformat() if flag.resolved_at else None,
        "created_at": flag.created_at.isoformat() if flag.created_at else None,
    }


@app.post("/api/admin/podcast/episodes", status_code=201)
def create_episode(
    slug: str = Query(default="ep-fictional", max_length=120),
    org_id: OrgId = ORG_ID,
    site_id: SiteId = SITE_ID,
) -> dict[str, str]:
    """Test/seed helper. In production episodes come from the episode module."""
    with SessionLocal() as session:
        episode = Episode(org_id=org_id, site_id=site_id, slug=slug)
        session.add(episode)
        session.commit()
        return {"id": str(episode.id), "slug": episode.slug, "org_id": str(episode.org_id)}


@app.post("/api/admin/podcast/episodes/{episode_id}/risk-flags")
def import_flags(
    episode_id: uuid.UUID,
    payload: ImportIn,
    org_id: OrgId = ORG_ID,
    staff_id: StaffId = "staff",
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    episode = live_episode(session, episode_id, org_id)
    for index, item in enumerate(payload.flags):
        if item.source not in SOURCES:
            raise bad("SOURCE_INVALID", index=index, allowed=sorted(SOURCES))
        if item.risk_type not in RISK_TYPES:
            raise bad("RISK_TYPE_INVALID", index=index, allowed=sorted(RISK_TYPES))
        if item.end_sec < item.start_sec:
            raise bad("SEC_RANGE_INVALID", index=index)
    rows = [
        {
            "org_id": episode.org_id,
            "site_id": episode.site_id,
            "episode_id": episode.id,
            "source": item.source,
            "risk_type": item.risk_type,
            "start_sec": item.start_sec,
            "end_sec": item.end_sec,
            "transcript_excerpt": item.transcript_excerpt,
            "ai_confidence": item.ai_confidence,
            "status": "open",
            "created_by": "ai-assistant" if item.source == "ai" else staff_id,
        }
        for item in payload.flags
    ]
    inserted_ids = session.execute(
        pg_insert(RiskFlag)
        .values(rows)
        .on_conflict_do_nothing(
            index_elements=["episode_id", "source", "start_sec", "risk_type"],
            index_where=text("deleted_at IS NULL"),
        )
        .returning(RiskFlag.id)
    ).all()
    session.commit()
    inserted = len(inserted_ids)
    total = int(
        session.scalar(
            select(func.count())
            .select_from(RiskFlag)
            .where(RiskFlag.episode_id == episode.id, RiskFlag.deleted_at.is_(None))
        )
        or 0
    )
    return {"inserted": inserted, "skipped": len(rows) - inserted, "total": total}


@app.get("/api/admin/podcast/episodes/{episode_id}/risk-flags")
def list_flags(
    episode_id: uuid.UUID,
    status: str | None = Query(default=None),
    org_id: OrgId = ORG_ID,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    episode = live_episode(session, episode_id, org_id)
    if status is not None and status not in STATUSES:
        raise bad("STATUS_INVALID", allowed=sorted(STATUSES))
    query = select(RiskFlag).where(RiskFlag.episode_id == episode.id, RiskFlag.deleted_at.is_(None))
    if status:
        query = query.where(RiskFlag.status == status)
    rows = session.scalars(query.order_by(RiskFlag.start_sec, RiskFlag.id)).all()
    return {"items": [serialize_flag(row) for row in rows], "count": len(rows)}


@app.patch("/api/admin/podcast/risk-flags/{flag_id}")
def resolve_flag(
    flag_id: uuid.UUID,
    payload: FlagPatch,
    org_id: OrgId = ORG_ID,
    staff_id: StaffId = "staff",
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    flag = live_flag(session, flag_id, org_id)
    if payload.status not in STATUSES:
        raise bad("STATUS_INVALID", allowed=sorted(STATUSES))
    if payload.status == "authorized" and payload.authorization_id is None:
        raise bad("AUTHORIZATION_REQUIRED")
    if payload.status == "false_positive" and not (payload.resolution_note or "").strip():
        raise bad("NOTE_REQUIRED")
    flag.status = payload.status
    if payload.resolution_note is not None:
        flag.resolution_note = payload.resolution_note
    if payload.authorization_id is not None:
        flag.authorization_id = payload.authorization_id
    if payload.status == "open":
        flag.resolved_by = None
        flag.resolved_at = None
    else:
        flag.resolved_by = staff_id
        flag.resolved_at = datetime.now(UTC)
    session.commit()
    return serialize_flag(flag)


@app.get("/api/admin/podcast/episodes/{episode_id}/authorization-gate")
def authorization_gate(
    episode_id: uuid.UUID,
    org_id: OrgId = ORG_ID,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    episode = live_episode(session, episode_id, org_id)
    rows = session.execute(
        select(RiskFlag.status, func.count())
        .where(RiskFlag.episode_id == episode.id, RiskFlag.deleted_at.is_(None))
        .group_by(RiskFlag.status)
    ).all()
    counts = dict.fromkeys(sorted(STATUSES), 0)
    for status_value, count in rows:
        counts[str(status_value)] = int(count)
    open_count = counts["open"]
    return {
        "episode_id": str(episode.id),
        "passed": open_count == 0,
        "open_count": open_count,
        "counts": counts,
    }


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
