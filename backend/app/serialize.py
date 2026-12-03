"""Explicit (allow-list) serialisers; secrets and hashes are never part of any allow-list."""
from datetime import date, datetime


def _v(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def ser(obj, *fields):
    return {f: _v(getattr(obj, f)) for f in fields}


USER_F = ("id", "email", "full_name", "role", "is_active", "created_at", "last_login_at")
ORG_F = ("id", "name", "slug", "currency", "timezone", "is_demo", "maker_checker_threshold_minor", "sla_hours",
         "settings", "created_at")
SOURCE_F = ("id", "name", "source_type", "mapping_json", "currency", "is_active", "is_demo", "created_at")
BATCH_F = ("id", "source_id", "uploaded_by", "filename", "content_hash", "status", "total_rows", "accepted_rows",
           "rejected_rows", "duplicate_rows", "warning_count", "errors_json", "is_demo", "created_at")
TXN_F = ("id", "source_id", "batch_id", "ext_ref", "amount_minor", "currency", "occurred_at", "counterparty",
         "narration", "account_ref", "kind", "reconciliation_status", "is_demo", "created_at")
EXC_F = ("id", "type", "status", "txn_id", "related_txn_id", "amount_minor", "currency", "title", "detail",
         "assignee_id", "due_at", "proposal_json", "ai_json", "is_demo", "created_at", "updated_at", "closed_at")
APPR_F = ("id", "exception_id", "maker_id", "checker_id", "action", "amount_minor", "requires_checker", "status",
          "note", "decision_note", "created_at", "decided_at")
AUDIT_F = ("id", "seq", "actor_id", "actor_email", "action", "entity_type", "entity_id", "before_json", "after_json",
           "ts", "prev_hash", "hash")
