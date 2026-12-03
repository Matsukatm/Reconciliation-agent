"""Audit log browsing, integrity verification and evidence exports (F9)."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

from flask import Blueprint, Response, g, jsonify, request
from sqlalchemy import select

from .. import audit, db
from ..models import (Approval, Attachment, AuditLog, ExceptionComment, ExceptionEvent, ExceptionRecord, Posting,
                      utcnow)
from ..security import ApiError, actor, get_or_404, paginate, require
from ..serialize import AUDIT_F, ser
from ..utils import csv_safe

bp = Blueprint("audit_api", __name__, url_prefix="/api")
MAX_EXPORT = 50000


def _query():
    q = select(AuditLog).where(AuditLog.org_id == g.org_id)
    a = request.args
    for f in ("action", "entity_type", "entity_id"):
        if a.get(f):
            q = q.where(getattr(AuditLog, f) == a[f])
    if a.get("actor_email"):
        q = q.where(AuditLog.actor_email == a["actor_email"])
    try:
        if a.get("date_from"):
            q = q.where(AuditLog.ts >= datetime.fromisoformat(a["date_from"]).replace(tzinfo=timezone.utc))
        if a.get("date_to"):
            q = q.where(AuditLog.ts < datetime.fromisoformat(a["date_to"]).replace(tzinfo=timezone.utc) + timedelta(days=1))
    except ValueError:
        raise ApiError("validation_error", "date_from/date_to must be ISO dates", 422)
    return q.order_by(AuditLog.seq.desc())


@bp.get("/audit")
@require("audit:read")
def list_audit():
    rows, meta = paginate(_query())
    return jsonify({"items": [ser(r, *AUDIT_F) for r in rows], **meta})


@bp.get("/audit/verify")
@require("audit:read")
def verify():
    res = audit.verify_chain(g.org_id)
    audit.log(g.org_id, "audit.verified", "audit_log", "", after={"ok": res["ok"], "checked": res["checked"]}, **actor())
    return jsonify(res)


def _j(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), default=str) if v is not None else ""


def make_csv(headers, rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(headers)
    for r in rows:
        w.writerow([csv_safe(c) for c in r])
    return out.getvalue().encode("utf-8-sig")


def make_pdf(title, meta, headers, rows, widths=None):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=24,
                            title=title)
    st = getSampleStyleSheet()
    small = st["BodyText"].clone("small", fontSize=7, leading=8.5)
    els = [Paragraph(escape(title), st["Title"])]
    for m in meta:
        els.append(Paragraph(escape(m), st["BodyText"]))
    els.append(Spacer(1, 8))
    data = [[Paragraph("<b>%s</b>" % escape(h), small) for h in headers]]
    for r in rows:
        data.append([Paragraph(escape(str(c if c is not None else ""))[:400], small) for c in r])
    avail = landscape(A4)[0] - 48
    widths = widths or [avail / len(headers)] * len(headers)
    t = Table(data, repeatRows=1, colWidths=widths)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    els.append(t)
    doc.build(els)
    return buf.getvalue()


def _respond(fmt, name, headers, rows, title, meta, widths=None):
    if fmt == "pdf":
        return Response(make_pdf(title, meta, headers, rows, widths), mimetype="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="%s.pdf"' % name})
    if fmt == "csv":
        return Response(make_csv(headers, rows), mimetype="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="%s.csv"' % name})
    raise ApiError("validation_error", "format must be csv or pdf", 422)


@bp.get("/audit/export")
@require("audit:export")
def export_audit():
    fmt = request.args.get("format", "csv")
    rows = db.session.execute(_query().order_by(None).order_by(AuditLog.seq).limit(MAX_EXPORT + 1)).scalars().all()
    if len(rows) > MAX_EXPORT:
        raise ApiError("too_many_rows", "Export exceeds %d rows; narrow the filters" % MAX_EXPORT, 413)
    chain = audit.verify_chain(g.org_id)
    headers = ["seq", "timestamp_utc", "actor", "action", "entity_type", "entity_id", "before", "after", "prev_hash", "hash"]
    data = [[r.seq, r.ts.astimezone(timezone.utc).isoformat(), r.actor_email, r.action, r.entity_type, r.entity_id,
             _j(r.before_json), _j(r.after_json), r.prev_hash, r.hash] for r in rows]
    meta = ["Organisation: %s (id %d)" % (g.org.name, g.org_id), "Generated (UTC): %s by %s" % (utcnow().isoformat(), g.user.email),
            "Rows: %d | Chain verified: %s (entries checked: %d) | Head hash: %s" % (len(rows), chain["ok"], chain["checked"], chain["head_hash"])]
    audit.log(g.org_id, "audit.exported", "audit_log", "", after={"format": fmt, "rows": len(rows), "chain_ok": chain["ok"]}, **actor())
    resp = _respond(fmt, "audit_log", headers, data, "Audit log evidence export", meta,
                    widths=[28, 75, 80, 75, 55, 40, 130, 130, 75, 75])
    resp.headers["X-Chain-Verified"] = str(chain["ok"]).lower()
    resp.headers["X-Chain-Head"] = chain["head_hash"]
    return resp


@bp.get("/exceptions/<int:eid>/evidence")
@require("audit:export")
def exception_evidence(eid):
    e = get_or_404(ExceptionRecord, eid)
    fmt = request.args.get("format", "csv")
    rows = []
    rows.append(["exception", e.id, "", "type=%s status=%s amount_minor=%d currency=%s title=%s" % (e.type, e.status, e.amount_minor, e.currency, e.title)])
    for x in db.session.execute(select(ExceptionEvent).where(ExceptionEvent.exception_id == eid, ExceptionEvent.org_id == g.org_id)
                                .order_by(ExceptionEvent.id)).scalars():
        rows.append(["event", x.id, x.created_at.isoformat(), "%s %s->%s by user %s %s" % (x.event_type, x.from_status, x.to_status, x.actor_id, _j(x.payload_json))])
    for c in db.session.execute(select(ExceptionComment).where(ExceptionComment.exception_id == eid, ExceptionComment.org_id == g.org_id)
                                .order_by(ExceptionComment.id)).scalars():
        rows.append(["comment", c.id, c.created_at.isoformat(), "user %d: %s" % (c.user_id, c.body)])
    for a in db.session.execute(select(Approval).where(Approval.exception_id == eid, Approval.org_id == g.org_id)).scalars():
        rows.append(["approval", a.id, (a.decided_at or a.created_at).isoformat(),
                     "action=%s amount=%d status=%s maker=%d checker=%s note=%s" % (a.action, a.amount_minor, a.status, a.maker_id, a.checker_id, a.note)])
    for p in db.session.execute(select(Posting).where(Posting.exception_id == eid)).scalars():
        rows.append(["posting", p.id, p.posted_at.isoformat(), "action=%s amount=%d by user %d" % (p.action, p.amount_minor, p.posted_by)])
    for a in db.session.execute(select(Attachment).where(Attachment.exception_id == eid, Attachment.org_id == g.org_id)).scalars():
        rows.append(["attachment", a.id, a.created_at.isoformat(), "%s sha256=%s size=%d" % (a.filename, a.sha256, a.size_bytes)])
    for r in db.session.execute(select(AuditLog).where(AuditLog.org_id == g.org_id, AuditLog.entity_type == "exception",
                                                      AuditLog.entity_id == str(eid)).order_by(AuditLog.seq)).scalars():
        rows.append(["audit", r.seq, r.ts.isoformat(), "%s by %s hash=%s" % (r.action, r.actor_email, r.hash)])
    chain = audit.verify_chain(g.org_id)
    meta = ["Evidence pack for exception %d" % eid, "Organisation: %s" % g.org.name,
            "Generated (UTC): %s by %s" % (utcnow().isoformat(), g.user.email),
            "Audit chain verified: %s (head %s)" % (chain["ok"], chain["head_hash"])]
    audit.log(g.org_id, "evidence.exported", "exception", eid, after={"format": fmt, "chain_ok": chain["ok"]}, **actor())
    return _respond(fmt, "exception_%d_evidence" % eid, ["kind", "id", "timestamp", "detail"], rows,
                    "Exception evidence pack", meta, widths=[60, 50, 120, 560])
