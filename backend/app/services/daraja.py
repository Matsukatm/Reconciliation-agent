"""F15 Safaricom Daraja C2B callbacks.

Authenticity model (Daraja does not sign callbacks, so source IP alone is NOT trusted):
  1. Unguessable per-organisation callback token in the URL path (256-bit, only its SHA-256 is stored).
  2. BusinessShortCode in the payload must equal the configured shortcode.
  3. Optional IP allow-list (set DARAJA_TRUSTED_PROXY=true to read X-Forwarded-For behind a proxy).
  4. Strict schema validation; amounts > 0; TransID format.
  5. Recommended in production: IP-allow-list at the edge + periodic reconciliation of C2B transactions against the
     M-Pesa statement (which is exactly what this product does).
Idempotency: UNIQUE(org, TransID) on callbacks and UNIQUE natural_key on transactions; a duplicate callback is
acknowledged with the same success body and only increments a counter. MSISDN is masked before storage.
"""
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from .. import audit, db
from ..models import DarajaCallback, DarajaConfig, ImportBatch, Source, Transaction, utcnow
from ..utils import mask_msisdn, sha256_hex, to_minor

ACCEPT = {"ResultCode": 0, "ResultDesc": "Accepted"}
REJECT = {"ResultCode": "C2B00012", "ResultDesc": "Rejected"}
_TRANS_ID = re.compile(r"^[A-Za-z0-9]{6,20}$")


def parse_payload(p, shortcode):
    """Return normalised dict or raise ValueError."""
    if not isinstance(p, dict):
        raise ValueError("payload must be an object")
    tid = str(p.get("TransID", ""))
    if not _TRANS_ID.match(tid):
        raise ValueError("invalid TransID")
    if str(p.get("BusinessShortCode", "")) != str(shortcode):
        raise ValueError("shortcode mismatch")
    try:
        amount = to_minor(str(p.get("TransAmount", "")), "KES")
    except ValueError:
        raise ValueError("invalid TransAmount")
    if amount <= 0:
        raise ValueError("amount must be positive")
    try:
        when = datetime.strptime(str(p.get("TransTime", "")), "%Y%m%d%H%M%S").replace(
            tzinfo=ZoneInfo("Africa/Nairobi")).astimezone(timezone.utc)
    except ValueError:
        raise ValueError("invalid TransTime")
    name = " ".join(str(p.get(k, "")).strip() for k in ("FirstName", "MiddleName", "LastName") if p.get(k)).strip()
    return {"trans_id": tid, "amount_minor": amount, "occurred_at": when, "name": re.sub(r"[\x00-\x1f]", "", name)[:200],
            "bill_ref": re.sub(r"[\x00-\x1f]", "", str(p.get("BillRefNumber", "")))[:40],
            "msisdn": mask_msisdn(p.get("MSISDN", "")), "trans_type": str(p.get("TransactionType", ""))[:30]}


def _daily_batch(org_id, source, day):
    h = "daraja:%s" % day
    b = db.session.execute(select(ImportBatch).where(ImportBatch.org_id == org_id, ImportBatch.source_id == source.id,
                                                     ImportBatch.content_hash == h)).scalar_one_or_none()
    if b is None:
        b = ImportBatch(org_id=org_id, source_id=source.id, filename="daraja-c2b-%s" % day, content_hash=h,
                        status="completed", is_demo=False)
        db.session.add(b)
        db.session.flush()
    return b


def process_confirmation(cfg, payload, client_ip):
    """Returns (http_status, body). Runs in the callback org's tenant context."""
    org_id = cfg.org_id
    if cfg.allowed_ips and client_ip not in cfg.allowed_ips:
        audit.log(org_id, "daraja.callback_rejected", "daraja", "", after={"reason": "ip_not_allowed", "ip": client_ip})
        return 403, {"error": {"code": "forbidden", "message": "Source not allowed"}}
    try:
        d = parse_payload(payload, cfg.shortcode)
    except ValueError as e:
        audit.log(org_id, "daraja.callback_rejected", "daraja", "", after={"reason": str(e)})
        return 400, {"error": {"code": "invalid_payload", "message": str(e)}}
    existing = db.session.execute(select(DarajaCallback).where(DarajaCallback.org_id == org_id,
                                                               DarajaCallback.trans_id == d["trans_id"])
                                  .with_for_update()).scalar_one_or_none()
    if existing:
        existing.duplicate_count += 1
        audit.log(org_id, "daraja.callback_duplicate", "daraja_callback", existing.id,
                  after={"trans_id": d["trans_id"], "duplicate_count": existing.duplicate_count})
        return 200, ACCEPT
    source = db.session.get(Source, cfg.source_id)
    sp = db.session.begin_nested()
    try:
        cb = DarajaCallback(org_id=org_id, trans_id=d["trans_id"], status="processed", duplicate_count=0,
                            payload_json={k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in d.items()})
        db.session.add(cb)
        db.session.flush()
        sp.commit()
    except IntegrityError:  # concurrent duplicate won the race
        sp.rollback()
        return 200, ACCEPT
    batch = _daily_batch(org_id, source, d["occurred_at"].date().isoformat())
    res = db.session.execute(pg_insert(Transaction).values(
        org_id=org_id, source_id=source.id, batch_id=batch.id, ext_ref=d["trans_id"], amount_minor=d["amount_minor"],
        currency=source.currency, occurred_at=d["occurred_at"], counterparty=d["name"],
        narration=("C2B %s %s" % (d["trans_type"], d["bill_ref"])).strip(), account_ref=d["bill_ref"], kind="normal",
        raw_json={"trans_id": d["trans_id"], "msisdn": d["msisdn"], "bill_ref": d["bill_ref"]},
        natural_key=sha256_hex("daraja|%d|%s" % (source.id, d["trans_id"])), reconciliation_status="unmatched",
        is_demo=False, created_at=utcnow()).on_conflict_do_nothing(constraint="uq_txn_natural_key")
        .returning(Transaction.id))
    row = res.first()
    if row:
        cb.txn_id = row[0]
        batch.total_rows += 1
        batch.accepted_rows += 1
    audit.log(org_id, "daraja.callback_processed", "daraja_callback", cb.id,
              after={"trans_id": d["trans_id"], "amount_minor": d["amount_minor"], "txn_id": cb.txn_id})
    return 200, ACCEPT


def validate_request(cfg, payload):
    try:
        parse_payload(payload, cfg.shortcode)
        return ACCEPT
    except ValueError:
        return REJECT
