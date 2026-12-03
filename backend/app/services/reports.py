"""F16 scheduled reconciliation reports: daily summary, ageing and variance, via e-mail / WhatsApp.

Scheduling: a schedule is due when the organisation's LOCAL hour >= hour_local and it has not run for the LOCAL date
(`last_run_date`), so a missed tick (worker down) catches up once and DST/timezone changes never double-send.
Delivery uses the notification queue (retry/backoff/dedupe); every run is logged in report_runs.
"""
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .. import audit, db
from ..models import Organisation, ReportRun, ReportSchedule, utcnow
from ..security import ApiError
from ..utils import fmt_minor
from . import checkoff, dashboard, notifications

TYPES = ("daily_summary", "ageing", "variance")


def generate(org, report_type, now=None):
    now = now or utcnow()
    cur = org.currency
    d = dashboard.summary(org, days=1, now=now)
    t, ex = d["totals"], d["exceptions"]
    f = lambda m: "%s %s" % (cur, fmt_minor(m, cur))
    local = now.astimezone(ZoneInfo(org.timezone)).date().isoformat()
    if report_type == "daily_summary":
        lines = ["Reconciliation summary for %s (%s)" % (org.name, local),
                 "Match rate: %s%% by count, %s%% by value (%d of %d transactions matched)" % (
                     t["match_rate_count"], t["match_rate_value"], t["matched"], t["transactions"]),
                 "Open exceptions: %d (overdue past SLA: %d)" % (ex["open"], ex["overdue"]),
                 "Value at risk: %s" % f(ex["value_at_risk_minor"]),
                 "Pending match proposals: %d" % t["proposed"]]
        summary = {"match_rate_count": t["match_rate_count"], "open": ex["open"], "overdue": ex["overdue"],
                   "value_at_risk_minor": ex["value_at_risk_minor"]}
    elif report_type == "ageing":
        lines = ["Exception ageing for %s (%s)" % (org.name, local)]
        lines += ["  %s days: %d exceptions, %s" % (k, v["count"], f(v["value_minor"])) for k, v in ex["by_age"].items()]
        summary = {"by_age": ex["by_age"]}
    else:
        lines = ["Variance report for %s (%s)" % (org.name, local)]
        for typ in ("amount_mismatch", "fee_mismatch", "unremitted_deduction"):
            v = ex["by_type"].get(typ, {"count": 0, "value_minor": 0})
            lines.append("  %s: %d open, %s" % (typ, v["count"], f(v["value_minor"])))
        co = [r for r in checkoff.compare(org) if r["status"] in ("short", "unremitted", "over")]
        lines.append("Check-off variances: %d employer-periods" % len(co))
        lines += ["  %s %s: expected %s, received %s (%s)" % (r["employer_ref"], r["period"], f(r["expected_minor"]),
                                                              f(r["received_minor"]), r["status"]) for r in co[:20]]
        summary = {"by_type": ex["by_type"], "checkoff_variances": len(co)}
    subject = "[%s] %s report %s" % (org.name, report_type.replace("_", " "), local)
    return subject, "\n".join(lines), summary


def run_report(org, report_type, channel, recipients, trigger="schedule", schedule=None, now=None):
    if report_type not in TYPES:
        raise ApiError("validation_error", "report_type must be one of %s" % ", ".join(TYPES), 422)
    now = now or utcnow()
    subject, body, summary = generate(org, report_type, now)
    local = now.astimezone(ZoneInfo(org.timezone)).date().isoformat()
    run = ReportRun(org_id=org.id, schedule_id=schedule.id if schedule else None, report_type=report_type, trigger=trigger,
                    summary_json=summary)
    db.session.add(run)
    db.session.flush()
    n = 0
    for r in recipients:
        key = "report:%s:%s:%s:%s" % (report_type, local if trigger == "schedule" else "run%d" % run.id, channel, r)
        if notifications.enqueue(org.id, channel, r, subject, body, key, now):
            n += 1
    run.notifications_created = n
    audit.log(org.id, "report.run", "report_run", run.id, after={"type": report_type, "trigger": trigger, "recipients": len(recipients),
                                                                 "queued": n})
    return run, subject, body


def run_due(now=None):
    now = now or utcnow()
    with db.system_context():
        org_ids = [i for (i,) in db.session.execute(select(Organisation.id)).all()]
    ran = 0
    for oid in org_ids:
        with db.tenant_context(oid):
            org = db.session.get(Organisation, oid)
            local = now.astimezone(ZoneInfo(org.timezone))
            for s in db.session.execute(select(ReportSchedule).where(
                    ReportSchedule.org_id == oid, ReportSchedule.enabled.is_(True)).with_for_update()).scalars():
                if local.hour >= s.hour_local and s.last_run_date != local.date().isoformat():
                    run_report(org, s.report_type, s.channel, s.recipients, "schedule", s, now)
                    s.last_run_date = local.date().isoformat()
                    ran += 1
            db.session.commit()
    return ran
