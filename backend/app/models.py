"""SQLAlchemy models. Money is integer minor units + explicit currency; timestamps are tz-aware.

Tenant-owned tables all carry `org_id` (enforced by PostgreSQL RLS, see backend/db/rls_policies.sql).
"""
from datetime import datetime, timezone
from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String,
                        Text, UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

ROLES = ("admin", "officer", "approver", "auditor")
SOURCE_TYPES = ("mpesa", "bank", "ledger")
EXCEPTION_TYPES = ("unmatched", "amount_mismatch", "duplicate", "reversal", "wrong_reference", "timing",
                   "fee_mismatch", "unremitted_deduction")
EXCEPTION_STATUSES = ("open", "assigned", "proposed", "approved", "posted", "closed")
TXN_STATUSES = ("unmatched", "proposed", "matched", "resolved", "excluded")


def utcnow():
    return datetime.now(timezone.utc)


def _in(col, values):
    return col + " IN (" + ",".join("'%s'" % v for v in values) + ")"


TS = DateTime(timezone=True)


class Organisation(Base):
    __tablename__ = "organisations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    timezone: Mapped[str] = mapped_column(String(64), default="Africa/Nairobi")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    parent_org_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # real org that spawned a demo sandbox
    maker_checker_threshold_minor: Mapped[int] = mapped_column(BigInteger, default=100000)
    sla_hours: Mapped[int] = mapped_column(Integer, default=72)
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class OrgMixin:
    org_id: Mapped[int] = mapped_column(Integer, ForeignKey("organisations.id", ondelete="CASCADE"), index=True)


class User(Base, OrgMixin):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint(_in("role", ROLES), name="ck_users_role"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class RefreshToken(Base, OrgMixin):
    __tablename__ = "refresh_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    family: Mapped[str] = mapped_column(String(36), index=True)
    expires_at: Mapped[datetime] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Source(Base, OrgMixin):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_source_org_name"),
                      CheckConstraint(_in("type", SOURCE_TYPES), name="ck_source_type"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    source_type: Mapped[str] = mapped_column("type", String(20))
    mapping_json: Mapped[dict] = mapped_column("mapping", JSONB, default=dict)
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    @property
    def side(self):
        return "ledger" if self.source_type == "ledger" else "external"


class ImportBatch(Base, OrgMixin):
    __tablename__ = "import_batches"
    __table_args__ = (UniqueConstraint("org_id", "source_id", "content_hash", name="uq_batch_file"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(Integer, ForeignKey("sources.id"), index=True)
    uploaded_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_hash: Mapped[str] = mapped_column(String(64))
    storage_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="processing")
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    accepted_rows: Mapped[int] = mapped_column(Integer, default=0)
    rejected_rows: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_rows: Mapped[int] = mapped_column(Integer, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, default=0)
    errors_json: Mapped[list] = mapped_column(JSONB, default=list)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class RawRow(Base, OrgMixin):
    __tablename__ = "raw_rows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(Integer, ForeignKey("import_batches.id", ondelete="CASCADE"), index=True)
    row_number: Mapped[int] = mapped_column(Integer)
    raw_json: Mapped[dict] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Transaction(Base, OrgMixin):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("org_id", "source_id", "natural_key", name="uq_txn_natural_key"),
        CheckConstraint(_in("reconciliation_status", TXN_STATUSES), name="ck_txn_status"),
        Index("ix_txn_org_status", "org_id", "reconciliation_status"),
        Index("ix_txn_match", "org_id", "currency", "amount_minor"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(Integer, ForeignKey("sources.id"), index=True)
    batch_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("import_batches.id"), nullable=True, index=True)
    ext_ref: Mapped[str] = mapped_column(String(120), default="")
    amount_minor: Mapped[int] = mapped_column(BigInteger)  # signed: + money in, - money out
    currency: Mapped[str] = mapped_column(String(3))
    occurred_at: Mapped[datetime] = mapped_column(TS)
    counterparty: Mapped[str] = mapped_column(String(200), default="")
    narration: Mapped[str] = mapped_column(Text, default="")
    account_ref: Mapped[str] = mapped_column(String(120), default="")
    kind: Mapped[str] = mapped_column(String(20), default="normal")  # normal | fee | reversal
    raw_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    natural_key: Mapped[str] = mapped_column(String(64))
    reconciliation_status: Mapped[str] = mapped_column(String(20), default="unmatched")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class ReconRun(Base, OrgMixin):
    __tablename__ = "recon_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    triggered_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    stats_json: Mapped[dict] = mapped_column(JSONB, default=dict)


class MatchGroup(Base, OrgMixin):
    __tablename__ = "match_groups"
    __table_args__ = (CheckConstraint("status IN ('confirmed','proposed','rejected','invalidated')", name="ck_mg_status"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("recon_runs.id"), nullable=True)
    stage: Mapped[int] = mapped_column(Integer)
    rule_id: Mapped[str] = mapped_column(String(60))
    match_type: Mapped[str] = mapped_column(String(20), default="one_to_one")
    score: Mapped[int] = mapped_column(Integer, default=100)  # 0..100 integer confidence (deterministic, no float drift)
    status: Mapped[str] = mapped_column(String(20), default="confirmed")
    pair_key: Mapped[str] = mapped_column(String(300), default="", index=True)
    evidence_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    decided_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    legs = relationship("MatchLeg", back_populates="group", lazy="selectin")


class MatchLeg(Base, OrgMixin):
    __tablename__ = "match_legs"
    __table_args__ = (Index("uq_leg_active_txn", "transaction_id", unique=True, postgresql_where=text("active")),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(Integer, ForeignKey("match_groups.id", ondelete="CASCADE"), index=True)
    transaction_id: Mapped[int] = mapped_column(Integer, ForeignKey("transactions.id"), index=True)
    side: Mapped[str] = mapped_column(String(10))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    group = relationship("MatchGroup", back_populates="legs")


class ExceptionRecord(Base, OrgMixin):
    __tablename__ = "exceptions"
    __table_args__ = (
        UniqueConstraint("org_id", "dedupe_key", name="uq_exc_dedupe"),
        CheckConstraint(_in("type", EXCEPTION_TYPES), name="ck_exc_type"),
        CheckConstraint(_in("status", EXCEPTION_STATUSES), name="ck_exc_status"),
        Index("ix_exc_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="open")
    txn_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("transactions.id"), nullable=True, index=True)
    related_txn_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("transactions.id"), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    title: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    assignee_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    sla_alert_sent_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    proposal_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ai_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class ExceptionEvent(Base, OrgMixin):
    """Immutable lifecycle history (append-only; UPDATE/DELETE blocked by trigger)."""
    __tablename__ = "exception_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_id: Mapped[int] = mapped_column(Integer, ForeignKey("exceptions.id"), index=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    event_type: Mapped[str] = mapped_column(String(40))
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class ExceptionComment(Base, OrgMixin):
    __tablename__ = "exception_comments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_id: Mapped[int] = mapped_column(Integer, ForeignKey("exceptions.id"), index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Attachment(Base, OrgMixin):
    __tablename__ = "attachments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_id: Mapped[int] = mapped_column(Integer, ForeignKey("exceptions.id"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_path: Mapped[str] = mapped_column(String(500))
    uploaded_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Approval(Base, OrgMixin):
    __tablename__ = "approvals"
    __table_args__ = (CheckConstraint("status IN ('pending','approved','rejected')", name="ck_appr_status"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_id: Mapped[int] = mapped_column(Integer, ForeignKey("exceptions.id"), index=True)
    maker_id: Mapped[int] = mapped_column(Integer)
    checker_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(30))
    amount_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    requires_checker: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    note: Mapped[str] = mapped_column(Text, default="")
    decision_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    __table_args__ = __table_args__ + (
        Index("uq_approval_pending", "exception_id", unique=True, postgresql_where=text("status = 'pending'")),)


class Posting(Base, OrgMixin):
    """A posted resolution. UNIQUE(exception_id) guarantees a resolution can never be posted twice."""
    __tablename__ = "postings"
    __table_args__ = (UniqueConstraint("exception_id", name="uq_posting_exception"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_id: Mapped[int] = mapped_column(Integer, ForeignKey("exceptions.id"))
    approval_id: Mapped[int] = mapped_column(Integer, ForeignKey("approvals.id"))
    action: Mapped[str] = mapped_column(String(30))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    posted_by: Mapped[int] = mapped_column(Integer)
    posted_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AuditLog(Base, OrgMixin):
    """Append-only, hash-chained (per organisation). See app/audit.py."""
    __tablename__ = "audit_log"
    __table_args__ = (UniqueConstraint("org_id", "seq", name="uq_audit_seq"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    seq: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_email: Mapped[str] = mapped_column(String(255), default="system")
    action: Mapped[str] = mapped_column(String(80))
    entity_type: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[str] = mapped_column(String(60), default="")
    before_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ts: Mapped[datetime] = mapped_column(TS)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class Alias(Base, OrgMixin):
    """Counterparty alias (F12/F14). Only status='active' aliases influence similarity."""
    __tablename__ = "aliases"
    __table_args__ = (UniqueConstraint("org_id", "alias_norm", name="uq_alias"),
                      CheckConstraint("status IN ('suggested','active','rejected')", name="ck_alias_status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alias_norm: Mapped[str] = mapped_column(String(200))
    canonical_norm: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="suggested")
    source_exception_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class RefRule(Base, OrgMixin):
    """Reference-equivalence rule (F14): ledger reference X is the same as statement reference Y."""
    __tablename__ = "ref_rules"
    __table_args__ = (UniqueConstraint("org_id", "ref_a", "ref_b", name="uq_ref_rule"),
                      CheckConstraint("status IN ('suggested','active','rejected')", name="ck_refrule_status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ref_a: Mapped[str] = mapped_column(String(120))
    ref_b: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="suggested")
    source_exception_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AiCall(Base, OrgMixin):
    __tablename__ = "ai_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model: Mapped[str] = mapped_column(String(80), default="")
    mode: Mapped[str] = mapped_column(String(20), default="ai")  # ai | rules_fallback
    status: Mapped[str] = mapped_column(String(30), default="ok")
    cost_micro_usd: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, index=True)


class DarajaConfig(Base, OrgMixin):
    __tablename__ = "daraja_configs"
    __table_args__ = (UniqueConstraint("org_id", name="uq_daraja_org"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shortcode: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[int] = mapped_column(Integer, ForeignKey("sources.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    allowed_ips: Mapped[list] = mapped_column(JSONB, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class DarajaCallback(Base, OrgMixin):
    __tablename__ = "daraja_callbacks"
    __table_args__ = (UniqueConstraint("org_id", "trans_id", name="uq_daraja_trans"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trans_id: Mapped[str] = mapped_column(String(40))
    payload_json: Mapped[dict] = mapped_column(JSONB)  # MSISDN masked
    status: Mapped[str] = mapped_column(String(20), default="processed")
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    txn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    received_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class CheckOffExpected(Base, OrgMixin):
    __tablename__ = "checkoff_expected"
    __table_args__ = (UniqueConstraint("org_id", "employer_ref", "employee_ref", "period", name="uq_checkoff_expected"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employer_ref: Mapped[str] = mapped_column(String(80))
    employer_name: Mapped[str] = mapped_column(String(200), default="")
    employee_ref: Mapped[str] = mapped_column(String(80))
    period: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    expected_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="KES")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class CheckOffRemittance(Base, OrgMixin):
    __tablename__ = "checkoff_remittances"
    __table_args__ = (Index("uq_remit_txn", "txn_id", unique=True, postgresql_where=text("txn_id IS NOT NULL")),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employer_ref: Mapped[str] = mapped_column(String(80))
    period: Mapped[str] = mapped_column(String(7))
    received_minor: Mapped[int] = mapped_column(BigInteger)
    txn_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("transactions.id"), nullable=True)
    reference: Mapped[str] = mapped_column(String(120), default="")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class NotificationSetting(Base, OrgMixin):
    __tablename__ = "notification_settings"
    __table_args__ = (UniqueConstraint("org_id", "channel", "recipient", name="uq_notif_setting"),
                      CheckConstraint("channel IN ('email','whatsapp')", name="ck_notif_channel"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(20))
    recipient: Mapped[str] = mapped_column(String(255))
    events: Mapped[list] = mapped_column(JSONB, default=list)  # e.g. ["sla_breach"]
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Notification(Base, OrgMixin):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("org_id", "dedupe_key", name="uq_notif_dedupe"),
                      CheckConstraint("status IN ('pending','sent','failed','dead')", name="ck_notif_status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(20))
    recipient: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    dedupe_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    next_attempt_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class ReportSchedule(Base, OrgMixin):
    __tablename__ = "report_schedules"
    __table_args__ = (CheckConstraint("report_type IN ('daily_summary','ageing','variance')", name="ck_report_type"),
                      CheckConstraint("channel IN ('email','whatsapp')", name="ck_report_channel"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_type: Mapped[str] = mapped_column(String(30))
    channel: Mapped[str] = mapped_column(String(20))
    recipients: Mapped[list] = mapped_column(JSONB, default=list)
    hour_local: Mapped[int] = mapped_column(Integer, default=7)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_date: Mapped[str | None] = mapped_column(String(10), nullable=True)  # local date YYYY-MM-DD


class ReportRun(Base, OrgMixin):
    __tablename__ = "report_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    report_type: Mapped[str] = mapped_column(String(30))
    trigger: Mapped[str] = mapped_column(String(20), default="schedule")
    summary_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    notifications_created: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class ApiKey(Base, OrgMixin):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    prefix: Mapped[str] = mapped_column(String(16), unique=True)
    key_hash: Mapped[str] = mapped_column(String(64))
    scopes: Mapped[list] = mapped_column(JSONB, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class WebhookEndpoint(Base, OrgMixin):
    __tablename__ = "webhook_endpoints"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(500))
    secret_enc: Mapped[str] = mapped_column(Text)  # Fernet-encrypted signing secret
    events: Mapped[list] = mapped_column(JSONB, default=list)  # [] = all events
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class WebhookDelivery(Base, OrgMixin):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (UniqueConstraint("endpoint_id", "event_id", name="uq_delivery_event"),
                      CheckConstraint("status IN ('pending','delivered','failed','exhausted')", name="ck_wh_status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    endpoint_id: Mapped[int] = mapped_column(Integer, ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), index=True)
    event_id: Mapped[str] = mapped_column(String(36))
    event_type: Mapped[str] = mapped_column(String(60))
    payload_json: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    next_attempt_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class WebhookAttempt(Base, OrgMixin):
    __tablename__ = "webhook_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    delivery_id: Mapped[int] = mapped_column(Integer, ForeignKey("webhook_deliveries.id", ondelete="CASCADE"), index=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


TENANT_TABLES = [t.name for t in Base.metadata.sorted_tables if "org_id" in t.c]
