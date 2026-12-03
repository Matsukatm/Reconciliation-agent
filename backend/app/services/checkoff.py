"""F17 employer check-off reconciliation.

Expected deductions are stored per employee/period (from the payroll schedule). Remittances are employer-level
receipts (linked bank/M-Pesa transactions or manual entries). Comparison is per employer+period:
    variance = received - expected
    status   = reconciled (0) | short (<0) | over (>0) | unremitted (nothing received)
Per-employee shortfall attribution is not possible from a single lump-sum remittance (documented limitation).
"""
import csv
import io
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import audit, db
from ..models import CheckOffExpected, CheckOffRemittance, ExceptionRecord, Transaction, utcnow
from ..security import ApiError
from ..utils import to_minor
from . import exceptions as exc_svc

import re
PERIOD = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def check_period(p):
    if not isinstance(p, str) or not PERIOD.match(p):
        raise ApiError("validation_error", "period must be YYYY-MM", 422)
    return p


def import_expected(org, data, is_demo=False):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ApiError("invalid_file", "File must be UTF-8 CSV", 422)
    rd = csv.DictReader(io.StringIO(text))
    need = {"employer_ref", "employee_ref", "period", "expected_amount"}
    if not rd.fieldnames or not need <= {h.strip() for h in rd.fieldnames}:
        raise ApiError("mapping_mismatch", "CSV needs columns: employer_ref, employee_ref, period, expected_amount "
                       "(optional employer_name)", 422)
    rows, errors = [], []
    for i, r in enumerate(rd, start=2):
        try:
            row = {"org_id": org.id, "employer_ref": (r["employer_ref"] or "").strip()[:80].upper(),
                   "employer_name": (r.get("employer_name") or "").strip()[:200],
                   "employee_ref": (r["employee_ref"] or "").strip()[:80], "period": check_period((r["period"] or "").strip()),
                   "expected_minor": abs(to_minor(r["expected_amount"], org.currency)), "currency": org.currency,
                   "is_demo": is_demo, "created_at": utcnow()}
            if not row["employer_ref"] or not row["employee_ref"]:
                raise ValueError("employer_ref/employee_ref required")
            rows.append(row)
        except (ValueError, ApiError) as e:
            errors.append({"row": i, "error": str(getattr(e, "message", e))[:150]})
    inserted = 0
    for i in range(0, len(rows), 500):
        res = db.session.execute(pg_insert(CheckOffExpected).values(rows[i:i + 500]).on_conflict_do_nothing(
            constraint="uq_checkoff_expected").returning(CheckOffExpected.id))
        inserted += len(res.all())
    return {"accepted": inserted, "duplicates": len(rows) - inserted, "rejected": len(errors), "errors": errors[:50]}


def add_remittance(org, employer_ref, period, txn_id=None, amount_minor=None, reference="", is_demo=False):
    employer_ref = (employer_ref or "").strip().upper()
    check_period(period)
    if not employer_ref:
        raise ApiError("validation_error", "employer_ref is required", 422)
    if txn_id is not None:
        t = db.session.get(Transaction, txn_id)
        if t is None or t.org_id != org.id or t.amount_minor <= 0:
            raise ApiError("validation_error", "txn_id must be a received (positive) transaction of this organisation", 422)
        if db.session.execute(select(CheckOffRemittance.id).where(CheckOffRemittance.txn_id == txn_id)).first():
            raise ApiError("conflict", "Transaction already linked to a remittance", 409)
        amount_minor, reference = t.amount_minor, reference or t.ext_ref
    elif not isinstance(amount_minor, int) or isinstance(amount_minor, bool) or amount_minor <= 0:
        raise ApiError("validation_error", "amount_minor (positive integer) or txn_id is required", 422)
    r = CheckOffRemittance(org_id=org.id, employer_ref=employer_ref, period=period, received_minor=amount_minor,
                           txn_id=txn_id, reference=(reference or "")[:120], is_demo=is_demo)
    db.session.add(r)
    db.session.flush()
    return r


def auto_link(org, employer_ref, period):
    """Link unlinked incoming transactions mentioning the employer ref, dated in [period start, +62 days)."""
    employer_ref = employer_ref.strip().upper()
    check_period(period)
    y, m = int(period[:4]), int(period[5:])
    start = datetime(y, m, 1, tzinfo=timezone.utc)
    end = start + timedelta(days=62)
    linked = {t for (t,) in db.session.execute(select(CheckOffRemittance.txn_id).where(
        CheckOffRemittance.org_id == org.id, CheckOffRemittance.txn_id.is_not(None))).all()}
    made = []
    for t in db.session.execute(select(Transaction).where(Transaction.org_id == org.id, Transaction.amount_minor > 0,
                                                          Transaction.occurred_at >= start, Transaction.occurred_at < end)
                                .order_by(Transaction.id)).scalars():
        hay = " ".join([t.ext_ref, t.narration, t.counterparty, t.account_ref]).upper()
        if t.id not in linked and employer_ref in hay:
            made.append(add_remittance(org, employer_ref, period, txn_id=t.id, is_demo=t.is_demo))
    return made


def compare(org, period=None):
    q_e = select(CheckOffExpected).where(CheckOffExpected.org_id == org.id)
    q_r = select(CheckOffRemittance).where(CheckOffRemittance.org_id == org.id)
    if period:
        check_period(period)
        q_e, q_r = q_e.where(CheckOffExpected.period == period), q_r.where(CheckOffRemittance.period == period)
    exp = defaultdict(lambda: {"expected": 0, "employees": set(), "name": ""})
    for e in db.session.execute(q_e).scalars():
        d = exp[(e.employer_ref, e.period)]
        d["expected"] += e.expected_minor
        d["employees"].add(e.employee_ref)
        d["name"] = d["name"] or e.employer_name
    rec = defaultdict(lambda: {"received": 0, "count": 0})
    for r in db.session.execute(q_r).scalars():
        d = rec[(r.employer_ref, r.period)]
        d["received"] += r.received_minor
        d["count"] += 1
    out = []
    for key in sorted(set(exp) | set(rec), key=lambda k: (k[1], k[0])):
        e, r = exp.get(key), rec.get(key)
        expected, received = (e["expected"] if e else 0), (r["received"] if r else 0)
        var = received - expected
        status = ("unremitted" if received == 0 else "reconciled" if var == 0 else "short" if var < 0 else "over") if expected else "unexpected"
        out.append({"employer_ref": key[0], "employer_name": e["name"] if e else "", "period": key[1],
                    "employees": len(e["employees"]) if e else 0, "expected_minor": expected, "received_minor": received,
                    "variance_minor": var, "remittances": r["count"] if r else 0, "status": status})
    return out


def raise_exceptions(org, now=None):
    """Create `unremitted_deduction` exceptions for unremitted/short employer-periods (idempotent)."""
    now = now or utcnow()
    keys = {k for (k,) in db.session.execute(select(ExceptionRecord.dedupe_key).where(ExceptionRecord.org_id == org.id)).all()}
    made = []
    for row in compare(org):
        if row["status"] in ("unremitted", "short"):
            key = "checkoff:%s:%s" % (row["employer_ref"], row["period"])
            e = exc_svc._new(org, now, keys, "unremitted_deduction", None, None, -row["variance_minor"],
                             "Unremitted deductions: %s %s" % (row["employer_ref"], row["period"]),
                             {k: row[k] for k in ("employer_ref", "period", "expected_minor", "received_minor", "variance_minor", "status")}, key)
            if e:
                made.append(e)
    return made
