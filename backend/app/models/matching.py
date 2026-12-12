"""
SQLAlchemy models for Exact-Variant Matching persistence (M6):
- `AttributeAlias`: human-reviewed attribute value equivalences ("Midnight" = "black")
- `SerpCache`: 6-hour Serper Shopping response cache + credit log
- `DecisionTrace`: pair-level audit trace (`source_spec_json`, `cand_spec_json`, `decision_json`, `versions`, `ts`)
- `ReviewQueueItem`: user "Wrong variant?" feedback & human review queue
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AttributeAlias(BaseModelTable := Base):
    __tablename__ = "attribute_aliases"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    attr_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    alias_value: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    canonical_value: Mapped[str] = mapped_column(String(128), nullable=False)
    approved_by: Mapped[str] = mapped_column(String(128), nullable=False, default="human_review")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class SerpCache(Base):
    __tablename__ = "serp_cache"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    query_text: Mapped[str] = mapped_column(String(500), nullable=False)
    response_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    credits_used: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DecisionTrace(Base):
    __tablename__ = "decision_traces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_spec_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    cand_spec_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    decision_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    versions: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {"comparator": "v2.0", "normalizer": "v2.0", "router": "m5_three_band"},
    )
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
        default=lambda: datetime.now(timezone.utc),
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="live", server_default="live")
    cost_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")


class ProviderUsage(Base):
    """Per-provider daily spend counter backing hard caps (AlterLab credits, GSTIN calls)."""

    __tablename__ = "provider_usage"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    credits_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class GstinCache(Base):
    __tablename__ = "gstin_cache"

    gstin: Mapped[str] = mapped_column(String(15), primary_key=True)
    response_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FetchCache(Base):
    """Per-URL successful-fetch cache. Failures and block pages are never stored."""

    __tablename__ = "fetch_cache"

    url_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    tier_used: Mapped[str | None] = mapped_column(String(16), nullable=True)
    html: Mapped[str] = mapped_column(Text, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)



class ReviewQueueItem(Base):
    __tablename__ = "review_queue"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    decision_trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    cand_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    reported_issue: Mapped[str] = mapped_column(Text, nullable=False, default="wrong_variant")
    source_spec_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    cand_spec_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class OracleCheck(Base):
    """Step 4 Extension Live Oracle check comparing MV3 extension DOM price vs server funnel price."""

    __tablename__ = "oracle_checks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    store: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ext_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    server_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    agree: Mapped[bool] = mapped_column(Boolean, nullable=False, index=True)
    tier_used: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snapshot_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
        default=lambda: datetime.now(timezone.utc),
    )


class CatalogProduct(Base):
    """Step 7 popular product catalog prioritized by lookup_count for scheduled ARQ refresh."""

    __tablename__ = "catalog_products"

    url_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    store: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pincode: Mapped[str] = mapped_column(String(16), nullable=False, default="411001")
    lookup_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, index=True)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CatalogPriceObservation(Base):
    """Step 7 contextualized price observation stored in Timescale/Postgres."""

    __tablename__ = "catalog_price_observations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    store: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="INR")
    pincode: Mapped[str] = mapped_column(String(16), nullable=False, default="411001")
    seller: Mapped[str | None] = mapped_column(String(256), nullable=True)
    condition: Mapped[str] = mapped_column(String(32), nullable=False, default="new")
    selected_variant_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    source_family: Mapped[str] = mapped_column(String(32), nullable=False)
    method: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
        default=lambda: datetime.now(timezone.utc),
    )


class DomainReputation(Base):
    """Learned allow/deny list for store domains, fed by the structural aggregator detector and human review."""

    __tablename__ = "domain_reputation"

    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)  # pending|deny|allow
    decided_by: Mapped[str] = mapped_column(String(32), nullable=False, default="detector")  # detector|auto|human
    detections: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_signals: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    last_url: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
