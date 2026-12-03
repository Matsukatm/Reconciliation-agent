"""Append-only, hash-chained audit log (F9).

hash_n = SHA-256( prev_hash || canonical_json(entry_n) ), per organisation, strictly increasing `seq`.
Canonical JSON: sorted keys, compact separators, UTF-8; timestamps as UTC ISO-8601 with microseconds.
Payloads must not contain floats (use ints/strings) so JSONB round-trips are byte-stable.
Appends take a per-organisation advisory lock so concurrent writers cannot fork the chain.
"""
import hashlib
import json
from datetime import timezone

from sqlalchemy import select, text

from . import db
from .models import AuditLog, utcnow

GENESIS = "0" * 64


def canonical(entry):
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _ts_iso(ts):
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def compute_hash(prev_hash, org_id, seq, actor_id, actor_email, action, entity_type, entity_id, before, after, ts):
    entry = {"org_id": org_id, "seq": seq, "actor_id": actor_id, "actor_email": actor_email, "action": action,
             "entity_type": entity_type, "entity_id": entity_id, "before": before, "after": after, "ts": _ts_iso(ts)}
    return hashlib.sha256((prev_hash + canonical(entry)).encode("utf-8")).hexdigest()


def log(org_id, action, entity_type, entity_id="", before=None, after=None, actor_id=None, actor_email="system"):
    """Append an audit entry inside the caller's transaction (commit is the caller's)."""
    s = db.session()
    s.execute(text("SELECT pg_advisory_xact_lock(7001, :o)"), {"o": org_id})
    last = s.execute(select(AuditLog.seq, AuditLog.hash).where(AuditLog.org_id == org_id)
                     .order_by(AuditLog.seq.desc()).limit(1)).first()
    seq, prev = (last.seq + 1, last.hash) if last else (1, GENESIS)
    ts = utcnow()
    entity_id = str(entity_id)
    h = compute_hash(prev, org_id, seq, actor_id, actor_email, action, entity_type, entity_id, before, after, ts)
    row = AuditLog(org_id=org_id, seq=seq, actor_id=actor_id, actor_email=actor_email, action=action,
                   entity_type=entity_type, entity_id=entity_id, before_json=before, after_json=after,
                   ts=ts, prev_hash=prev, hash=h)
    s.add(row)
    s.flush()
    return row


def verify_chain(org_id):
    """Recompute the chain. Detects edits, reordering and mid-chain deletion/gaps."""
    s = db.session()
    rows = s.execute(select(AuditLog).where(AuditLog.org_id == org_id).order_by(AuditLog.seq)).scalars().all()
    prev, expected_seq = GENESIS, 1
    for r in rows:
        if r.seq != expected_seq:
            return {"ok": False, "checked": expected_seq - 1, "first_bad_seq": r.seq,
                    "reason": "sequence gap (expected %d)" % expected_seq, "head_hash": prev}
        if r.prev_hash != prev:
            return {"ok": False, "checked": expected_seq - 1, "first_bad_seq": r.seq,
                    "reason": "prev_hash mismatch", "head_hash": prev}
        h = compute_hash(prev, org_id, r.seq, r.actor_id, r.actor_email, r.action, r.entity_type, r.entity_id,
                         r.before_json, r.after_json, r.ts)
        if h != r.hash:
            return {"ok": False, "checked": expected_seq - 1, "first_bad_seq": r.seq,
                    "reason": "hash mismatch (entry content altered)", "head_hash": prev}
        prev, expected_seq = r.hash, expected_seq + 1
    return {"ok": True, "checked": len(rows), "first_bad_seq": None, "reason": "", "head_hash": prev}
