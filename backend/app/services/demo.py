"""F20 synthetic demonstration environment.

SAFETY RULES (enforced here AND by a DB trigger on exception_events):
  * Seeding / reset only ever run against an organisation with is_demo = TRUE (checked on the row, not on caller input).
  * Every DELETE predicate contains `org_id = <demo org id>`; tables carrying an is_demo flag also require is_demo = TRUE.
  * Audit entries are written against the DEMO organisation id (never the caller's real organisation).
  * The audit log itself is never deleted (append-only); a reset is recorded in it.
"""
import io
import os
import random
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, text

from .. import audit, db
from ..models import (AiCall, Alias, Approval, Attachment, CheckOffExpected, CheckOffRemittance, ExceptionComment,
                      ExceptionEvent, ExceptionRecord, ImportBatch, MatchGroup, MatchLeg, Notification, Organisation,
                      Posting, RawRow, ReconRun, RefRule, ReportRun, Source, Transaction, utcnow)
from ..security import ApiError
from . import checkoff, exceptions as exc_svc, ingestion

NAMES = ["JOHN DOE", "JANE WANJIRU", "PETER OMONDI", "MARY ACHIENG", "SAMUEL KIPROP", "GRACE NJERI", "DAVID MUTUA",
         "ALICE WAMBUI", "JAMES OTIENO", "RUTH CHEBET", "PAUL KAMAU", "ESTHER AKINYI", "BRIAN KOECH", "LUCY MUMBI",
         "KEVIN MAINA", "FAITH NYAMBURA", "DENNIS ONYANGO", "SARAH JEPKOECH", "ELIJAH KARIUKI", "NANCY ATIENO"]
SOURCE_DEFS = (("Demo Ledger", "ledger"), ("Demo M-Pesa", "mpesa"))


def _require_demo(org):
    if org is None or not org.is_demo:
        raise ApiError("forbidden", "This operation is only allowed on a demo organisation", 403)


def build_dataset(today_local):
    """Deterministic CSV payloads with planted discrepancies. Returns (ledger_csv, mpesa_csv, plan)."""
    rnd = random.Random(7)
    base = today_local - timedelta(days=20)
    led, mp = [], []

    def day(n):
        return base + timedelta(days=n)

    def L(ref, d, amt, cust, narr="Payment"):
        led.append("%s,%s,%.2f,%s,%s,ACC-%s" % (ref, d.isoformat(), amt, cust, narr, ref[-3:] if ref else "000"))

    def M(ref, d, hh, paid, withdrawn, details):
        mp.append("%s,%s %02d:%02d:00,%s,%s,%s" % (ref, d.isoformat(), hh, rnd.randint(0, 59),
                                                   ("%.2f" % paid) if paid else "", ("%.2f" % withdrawn) if withdrawn else "", details))

    def det(name):
        return "Funds received from 2547%08d - %s" % (rnd.randint(10**7, 10**8 - 1), name)
    exact = []
    for i in range(30):
        ref, name, amt, d = "RC%d" % (1000 + i), rnd.choice(NAMES), rnd.randint(10, 400) * 50.0, day(rnd.randint(0, 14))
        exact.append((ref, d))
        L(ref, d, amt, name)
        M(ref, d, rnd.randint(8, 17), amt, 0, det(name))
    for i in range(4):  # amount mismatches
        ref, name, amt, d = "RM%d" % (200 + i), rnd.choice(NAMES), rnd.randint(20, 300) * 50.0, day(rnd.randint(0, 14))
        L(ref, d, amt, name)
        M(ref, d, 11, amt - 100.0, 0, det(name))
    for i in range(4):  # in ledger, missing on statement
        L("RX%d" % (300 + i), day(rnd.randint(0, 14)), rnd.randint(20, 200) * 50.0, rnd.choice(NAMES))
    for i in range(3):  # on statement, not in ledger
        M("RU%d" % (400 + i), day(rnd.randint(0, 14)), 14, rnd.randint(5, 80) * 50.0, 0, det(rnd.choice(NAMES)))
    for ref, d in exact[:2]:  # statement duplicates (re-export)
        amt = [x for x in led if x.startswith(ref + ",")][0].split(",")[2]
        M(ref, d + timedelta(days=1), 9, float(amt), 0, det(rnd.choice(NAMES)))
    for i in range(2):
        M("FEE%d" % i, day(5 + i), 16, 0, 33.0, "Pay Bill Charge")
    M("REV1", day(9), 10, 0, 500.0, "Reversal of RC1003")
    for i in range(2):  # split settlements: one ledger item paid in two statement lines
        d = day(3 + i)
        L("", d, 3000.0, "KILIMO SACCO %d" % i, "Batch remittance")
        M("RS%d" % (500 + i * 2), d, 12, 1800.0, 0, det("KILIMO SACCO %d" % i))
        M("RS%d" % (501 + i * 2), d, 13, 1200.0, 0, det("KILIMO SACCO %d" % i))
    for i in range(3):  # fuzzy: name abbreviated, different reference, a few days apart
        amt, d = 1500.0 + i * 100, day(2 + i)
        L("FZ%d" % (600 + i), d, amt, "JOHN KAMAU MWANGI", "School fees")
        M("QK%d" % (700 + i), d + timedelta(days=5), 15, amt, 0, det("J KAMAU MWANGI"))
    for i in range(2):  # timing differences
        d = day(1 + i)
        L("TM%d" % (800 + i), d, 2200.0 + i * 50, rnd.choice(NAMES))
        M("TM%d" % (800 + i), d + timedelta(days=12), 10, 2200.0 + i * 50, 0, det(rnd.choice(NAMES)))
    lh = "Reference,Date,Amount,Customer,Narration,Account\n"
    mh = "Receipt No.,Completion Time,Paid In,Withdrawn,Details\n"
    plan = {"ledger_rows": len(led), "mpesa_rows": len(mp)}
    return lh + "\n".join(led) + "\n", mh + "\n".join(mp) + "\n", plan


def _ensure_sources(org):
    out = {}
    for name, typ in SOURCE_DEFS:
        s = db.session.execute(select(Source).where(Source.org_id == org.id, Source.name == name)).scalar_one_or_none()
        if s is None:
            s = Source(org_id=org.id, name=name, source_type=typ, mapping_json=ingestion.validate_mapping(None, typ),
                       currency=org.currency, is_demo=True)
            if typ == "mpesa":
                s.mapping_json["date_formats"] = ["%Y-%m-%d %H:%M:%S"]
            if typ == "ledger":
                s.mapping_json["date_formats"] = ["%Y-%m-%d"]
            db.session.add(s)
            db.session.flush()
        out[typ] = s
    return out


def generate_synthetic_dataset(org_id, actor_email, currency):
    """Seed a demo organisation: sources, imports (through the real import service), check-offs, reconciliation."""
    org = db.session.get(Organisation, org_id)
    _require_demo(org)
    if currency and currency.upper() != org.currency:
        raise ApiError("validation_error", "currency must match the demo organisation's currency", 422)
    today = utcnow().astimezone(ZoneInfo(org.timezone)).date()
    src = _ensure_sources(org)
    ledger_csv, mpesa_csv, plan = build_dataset(today)
    r1 = ingestion.import_file(org.id, src["ledger"], None, "demo_ledger.csv", ledger_csv.encode(), is_demo=True, actor_email=actor_email)
    r2 = ingestion.import_file(org.id, src["mpesa"], None, "demo_mpesa.csv", mpesa_csv.encode(), is_demo=True, actor_email=actor_email)
    # check-off: previous month, 3 employers x 8 employees at 1,000 each; one remitted in full, one short, one missing
    prev = (today.replace(day=1) - timedelta(days=1))
    period = "%04d-%02d" % (prev.year, prev.month)
    rows = ["employer_ref,employer_name,employee_ref,period,expected_amount"]
    for emp, name in (("EMP-ALPHA", "Alpha Schools"), ("EMP-BETA", "Beta Hospital"), ("EMP-GAMMA", "Gamma County")):
        rows += ["%s,%s,E%03d,%s,1000.00" % (emp, name, n, period) for n in range(1, 9)]
    co = checkoff.import_expected(org, "\n".join(rows).encode(), is_demo=True)
    checkoff.add_remittance(org, "EMP-ALPHA", period, amount_minor=800000, reference="Alpha check-off", is_demo=True)
    checkoff.add_remittance(org, "EMP-BETA", period, amount_minor=650000, reference="Beta check-off", is_demo=True)
    run, stats = exc_svc.reconcile(org)
    co_exc = checkoff.raise_exceptions(org)
    audit.log(org.id, "demo.seeded", "organisation", org.id, after={"ledger": r1["accepted"], "mpesa": r2["accepted"],
                                                                    "checkoff_rows": co["accepted"],
                                                                    "exceptions": stats["exceptions_created"] + len(co_exc)},
              actor_email=actor_email)
    return {"ledger_rows": r1["accepted"], "mpesa_rows": r2["accepted"], "checkoff_rows": co["accepted"],
            "checkoff_period": period, "reconciliation": stats, "checkoff_exceptions": len(co_exc)}


def reset_demo(org, actor_id, actor_email):
    """Delete ONLY demo data of this demo org, then reseed. Raises 403 for non-demo organisations."""
    _require_demo(org)
    oid = org.id
    s = db.session
    s.execute(text("SELECT set_config('app.demo_reset', 'on', true)"))
    paths = [p for (p,) in s.execute(select(Attachment.storage_path).where(Attachment.org_id == oid)).all()]
    counts = {}

    def wipe(model, *extra):
        r = s.execute(delete(model).where(model.org_id == oid, *extra))
        counts[model.__tablename__] = r.rowcount

    wipe(MatchLeg)
    wipe(MatchGroup)
    wipe(ExceptionEvent)
    wipe(ExceptionComment)
    wipe(Attachment)
    wipe(Posting)
    wipe(Approval)
    wipe(ExceptionRecord, ExceptionRecord.is_demo.is_(True))
    wipe(CheckOffRemittance, CheckOffRemittance.is_demo.is_(True))
    wipe(CheckOffExpected, CheckOffExpected.is_demo.is_(True))
    wipe(RawRow)
    wipe(Transaction, Transaction.is_demo.is_(True))
    wipe(ImportBatch, ImportBatch.is_demo.is_(True))
    wipe(ReconRun)
    wipe(AiCall)
    wipe(Alias)
    wipe(RefRule)
    wipe(ReportRun)
    wipe(Notification)
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass
    audit.log(oid, "demo.reset", "organisation", oid, after={"deleted": counts}, actor_id=actor_id, actor_email=actor_email)
    return generate_synthetic_dataset(oid, actor_email, org.currency)
