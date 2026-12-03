"""F10 dashboard metrics. Definitions (also documented in docs/ARCHITECTURE.md):

match_rate_count = matched / (matched + proposed + unmatched)   [resolved/excluded transactions are out of the base]
match_rate_value = sum|amount| matched / sum|amount| of the same base
value_at_risk    = sum |amount_minor| of exceptions in open|assigned|proposed|approved (not yet posted/closed)
age buckets      = days since exception creation: 0-1, 2-3, 4-7, 8-30, 30+ (open exceptions only)
daily trend      = per local calendar day: transactions imported, match groups confirmed, exceptions raised
All figures are tenant-scoped (org_id filter + RLS).
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select

from .. import db
from ..models import ExceptionRecord, MatchGroup, Transaction, utcnow

OPEN = ("open", "assigned", "proposed", "approved")
BUCKETS = [("0-1", 0, 1), ("2-3", 2, 3), ("4-7", 4, 7), ("8-30", 8, 30), ("30+", 31, 10**6)]


def bucket_for(days):
    for name, lo, hi in BUCKETS:
        if lo <= days <= hi:
            return name
    return "30+"


def summary(org, days=14, now=None):
    now = now or utcnow()
    oid, tz = org.id, org.timezone
    absamt = func.abs(Transaction.amount_minor)
    base = select(Transaction.reconciliation_status, func.count(), func.coalesce(func.sum(absamt), 0)).where(
        Transaction.org_id == oid, Transaction.reconciliation_status.in_(("matched", "proposed", "unmatched"))
    ).group_by(Transaction.reconciliation_status)
    st = {r[0]: (r[1], int(r[2])) for r in db.session.execute(base).all()}
    tc = sum(v[0] for v in st.values())
    tv = sum(v[1] for v in st.values())
    mc, mv = st.get("matched", (0, 0))
    totals = {"transactions": tc, "matched": mc, "proposed": st.get("proposed", (0, 0))[0],
              "unmatched": st.get("unmatched", (0, 0))[0],
              "match_rate_count": round(100 * mc / tc, 2) if tc else 0.0,
              "match_rate_value": round(100 * mv / tv, 2) if tv else 0.0}

    ex = db.session.execute(select(ExceptionRecord.type, ExceptionRecord.status, ExceptionRecord.created_at,
                                   ExceptionRecord.amount_minor, ExceptionRecord.due_at)
                            .where(ExceptionRecord.org_id == oid, ExceptionRecord.status.in_(OPEN))).all()
    by_type, buckets, var, overdue = {}, {b[0]: {"count": 0, "value_minor": 0} for b in BUCKETS}, 0, 0
    for t, s, created, amt, due in ex:
        d = by_type.setdefault(t, {"count": 0, "value_minor": 0})
        d["count"] += 1
        d["value_minor"] += abs(amt)
        b = buckets[bucket_for((now - created).days)]
        b["count"] += 1
        b["value_minor"] += abs(amt)
        var += abs(amt)
        if due and due < now:
            overdue += 1
    by_status = {r[0]: r[1] for r in db.session.execute(
        select(ExceptionRecord.status, func.count()).where(ExceptionRecord.org_id == oid)
        .group_by(ExceptionRecord.status)).all()}

    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    start = today - timedelta(days=days - 1)
    start_ts = __import__("datetime").datetime.combine(start, __import__("datetime").time.min, tzinfo=zone)

    def per_day(col, *where):
        d = func.date(func.timezone(tz, col))
        return {r[0]: r[1] for r in db.session.execute(
            select(d, func.count()).where(*where, col >= start_ts).group_by(d)).all()}
    imp = per_day(Transaction.created_at, Transaction.org_id == oid)
    mat = per_day(MatchGroup.created_at, MatchGroup.org_id == oid, MatchGroup.status == "confirmed")
    exc = per_day(ExceptionRecord.created_at, ExceptionRecord.org_id == oid)
    trend = []
    for i in range(days):
        d = start + timedelta(days=i)
        trend.append({"date": d.isoformat(), "imported": imp.get(d, 0), "matched_groups": mat.get(d, 0),
                      "exceptions_raised": exc.get(d, 0)})
    return {"currency": org.currency, "totals": totals,
            "exceptions": {"open": len(ex), "overdue": overdue, "value_at_risk_minor": var, "by_type": by_type,
                           "by_age": buckets, "by_status": by_status},
            "trend": trend, "generated_at": now.isoformat()}
