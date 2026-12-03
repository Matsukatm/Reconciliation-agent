"""Report schedules, preview and run-now (F16)."""
from flask import Blueprint, g, jsonify, request
from sqlalchemy import select

from .. import audit, db
from ..models import ReportRun, ReportSchedule
from ..security import ApiError, actor, get_or_404, json_body, paginate, require, require_fields
from ..services import reports

bp = Blueprint("reports_api", __name__, url_prefix="/api/reports")


def _sched(s):
    return {"id": s.id, "report_type": s.report_type, "channel": s.channel, "recipients": s.recipients,
            "hour_local": s.hour_local, "enabled": s.enabled, "last_run_date": s.last_run_date}


def _check_recipients(channel, rec):
    if channel not in ("email", "whatsapp"):
        raise ApiError("validation_error", "channel must be email or whatsapp", 422)
    if not isinstance(rec, list) or not rec or len(rec) > 20 or not all(isinstance(r, str) and 3 <= len(r) <= 255 for r in rec):
        raise ApiError("validation_error", "recipients must be a list of 1-20 addresses/numbers", 422)
    if channel == "email" and not all("@" in r for r in rec):
        raise ApiError("validation_error", "invalid e-mail recipient", 422)
    return [r.strip() for r in rec]


@bp.get("/preview")
@require("reports:read")
def preview():
    t = request.args.get("type", "daily_summary")
    if t not in reports.TYPES:
        raise ApiError("validation_error", "unknown report type", 422)
    subject, body, summary = reports.generate(g.org, t)
    return jsonify({"subject": subject, "body": body, "summary": summary})


@bp.get("/schedules")
@require("reports:read")
def list_schedules():
    rows = db.session.execute(select(ReportSchedule).where(ReportSchedule.org_id == g.org_id).order_by(ReportSchedule.id)).scalars()
    return jsonify({"items": [_sched(s) for s in rows]})


@bp.post("/schedules")
@require("reports:manage")
def create_schedule():
    d = json_body()
    require_fields(d, "report_type", "channel", "recipients")
    if d["report_type"] not in reports.TYPES:
        raise ApiError("validation_error", "unknown report_type", 422)
    hour = d.get("hour_local", 7)
    if not isinstance(hour, int) or not 0 <= hour <= 23:
        raise ApiError("validation_error", "hour_local must be 0-23", 422)
    s = ReportSchedule(org_id=g.org_id, report_type=d["report_type"], channel=d["channel"],
                       recipients=_check_recipients(d["channel"], d["recipients"]), hour_local=hour, enabled=True)
    db.session.add(s)
    db.session.flush()
    audit.log(g.org_id, "report.schedule_created", "report_schedule", s.id, after=_sched(s), **actor())
    return jsonify(_sched(s)), 201


@bp.patch("/schedules/<int:sid>")
@require("reports:manage")
def update_schedule(sid):
    s = get_or_404(ReportSchedule, sid)
    d = json_body()
    if "enabled" in d:
        if not isinstance(d["enabled"], bool):
            raise ApiError("validation_error", "enabled must be boolean", 422)
        s.enabled = d["enabled"]
    if "hour_local" in d:
        if not isinstance(d["hour_local"], int) or not 0 <= d["hour_local"] <= 23:
            raise ApiError("validation_error", "hour_local must be 0-23", 422)
        s.hour_local = d["hour_local"]
    if "recipients" in d:
        s.recipients = _check_recipients(s.channel, d["recipients"])
    audit.log(g.org_id, "report.schedule_updated", "report_schedule", s.id, after=_sched(s), **actor())
    return jsonify(_sched(s))


@bp.delete("/schedules/<int:sid>")
@require("reports:manage")
def delete_schedule(sid):
    s = get_or_404(ReportSchedule, sid)
    audit.log(g.org_id, "report.schedule_deleted", "report_schedule", s.id, before=_sched(s), **actor())
    db.session.delete(s)
    return jsonify({"ok": True})


@bp.post("/run")
@require("reports:run")
def run_now():
    d = json_body()
    require_fields(d, "report_type", "channel", "recipients")
    rec = _check_recipients(d["channel"], d["recipients"])
    run, subject, body = reports.run_report(g.org, d["report_type"], d["channel"], rec, trigger="manual")
    return jsonify({"run_id": run.id, "queued": run.notifications_created, "subject": subject, "body": body}), 201


@bp.get("/runs")
@require("reports:read")
def runs():
    q = select(ReportRun).where(ReportRun.org_id == g.org_id).order_by(ReportRun.id.desc())
    rows, meta = paginate(q, default=20)
    return jsonify({"items": [{"id": r.id, "schedule_id": r.schedule_id, "report_type": r.report_type, "trigger": r.trigger,
                               "notifications_created": r.notifications_created, "summary": r.summary_json,
                               "created_at": r.created_at.isoformat()} for r in rows], **meta})
