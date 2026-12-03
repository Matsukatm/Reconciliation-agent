"""Exception management (F5, F6)."""
import os
from datetime import timedelta

from flask import Blueprint, current_app, g, jsonify, request, send_file
from sqlalchemy import select
from werkzeug.utils import secure_filename

from .. import audit, db
from ..models import (Approval, Attachment, EXCEPTION_STATUSES, EXCEPTION_TYPES, ExceptionComment, ExceptionEvent,
                      ExceptionRecord, Posting, Transaction, utcnow)
from ..security import ApiError, get_or_404, json_body, paginate, require
from ..serialize import APPR_F, EXC_F, TXN_F, ser
from ..services import exceptions as svc
from ..utils import sha256_hex

bp = Blueprint("exceptions", __name__, url_prefix="/api/exceptions")
ALLOWED_ATT = {".pdf", ".png", ".jpg", ".jpeg", ".csv", ".txt", ".xlsx"}
MAX_ATT = 5 * 1024 * 1024


def exc_dict(e):
    d = ser(e, *EXC_F)
    d["age_hours"] = int((utcnow() - e.created_at).total_seconds() // 3600) if e.status != "closed" else None
    d["sla_breached"] = bool(e.due_at and e.status in svc.OPEN_STATES and e.due_at < utcnow())
    return d


@bp.get("")
@require("exc:read")
def list_exceptions():
    q = select(ExceptionRecord).where(ExceptionRecord.org_id == g.org_id)
    a = request.args
    if a.get("status"):
        if a["status"] not in EXCEPTION_STATUSES:
            raise ApiError("validation_error", "unknown status", 422)
        q = q.where(ExceptionRecord.status == a["status"])
    if a.get("type"):
        if a["type"] not in EXCEPTION_TYPES:
            raise ApiError("validation_error", "unknown type", 422)
        q = q.where(ExceptionRecord.type == a["type"])
    if a.get("assignee_id"):
        q = q.where(ExceptionRecord.assignee_id == a.get("assignee_id", type=int))
    if a.get("mine") in ("1", "true"):
        q = q.where(ExceptionRecord.assignee_id == g.user.id)
    if a.get("open_only") in ("1", "true"):
        q = q.where(ExceptionRecord.status.in_(svc.OPEN_STATES))
    if a.get("breached") in ("1", "true"):
        q = q.where(ExceptionRecord.status.in_(svc.OPEN_STATES), ExceptionRecord.due_at < utcnow())
    if a.get("q"):
        q = q.where(ExceptionRecord.title.ilike("%" + a["q"].replace("%", "")[:80] + "%"))
    q = q.order_by(ExceptionRecord.created_at.desc(), ExceptionRecord.id.desc())
    rows, meta = paginate(q)
    return jsonify({"items": [exc_dict(e) for e in rows], **meta})


@bp.get("/<int:eid>")
@require("exc:read")
def detail(eid):
    e = get_or_404(ExceptionRecord, eid)
    d = exc_dict(e)
    ids = [i for i in (e.txn_id, e.related_txn_id) if i]
    d["transactions"] = [ser(t, *TXN_F) for t in db.session.execute(
        select(Transaction).where(Transaction.org_id == g.org_id, Transaction.id.in_(ids))).scalars()] if ids else []
    d["events"] = [{"id": x.id, "actor_id": x.actor_id, "event_type": x.event_type, "from_status": x.from_status,
                    "to_status": x.to_status, "payload": x.payload_json, "created_at": x.created_at.isoformat()}
                   for x in db.session.execute(select(ExceptionEvent).where(ExceptionEvent.exception_id == eid,
                                               ExceptionEvent.org_id == g.org_id).order_by(ExceptionEvent.id)).scalars()]
    d["comments"] = [{"id": c.id, "user_id": c.user_id, "body": c.body, "created_at": c.created_at.isoformat()}
                     for c in db.session.execute(select(ExceptionComment).where(
                         ExceptionComment.exception_id == eid, ExceptionComment.org_id == g.org_id)
                         .order_by(ExceptionComment.id)).scalars()]
    d["attachments"] = [{"id": a.id, "filename": a.filename, "size_bytes": a.size_bytes, "sha256": a.sha256,
                         "uploaded_by": a.uploaded_by, "created_at": a.created_at.isoformat()}
                        for a in db.session.execute(select(Attachment).where(Attachment.exception_id == eid,
                                                    Attachment.org_id == g.org_id)).scalars()]
    d["approvals"] = [ser(a, *APPR_F) for a in db.session.execute(select(Approval).where(
        Approval.exception_id == eid, Approval.org_id == g.org_id).order_by(Approval.id)).scalars()]
    p = db.session.execute(select(Posting).where(Posting.exception_id == eid)).scalar_one_or_none()
    d["posting"] = {"id": p.id, "action": p.action, "amount_minor": p.amount_minor, "posted_by": p.posted_by,
                    "posted_at": p.posted_at.isoformat()} if p else None
    return jsonify(d)


@bp.post("/<int:eid>/assign")
@require("exc:work")
def assign(eid):
    e = svc.lock(eid, g.org_id)
    data = json_body()
    try:
        assignee = int(data.get("assignee_id"))
    except (TypeError, ValueError):
        raise ApiError("validation_error", "assignee_id is required", 422)
    svc.assign(e, assignee, g.user)
    return jsonify(exc_dict(e))


@bp.post("/<int:eid>/comments")
@require("exc:work")
def add_comment(eid):
    e = get_or_404(ExceptionRecord, eid)
    c = svc.comment(e, json_body().get("body"), g.user)
    return jsonify({"id": c.id, "body": c.body, "user_id": c.user_id, "created_at": c.created_at.isoformat()}), 201


@bp.post("/<int:eid>/attachments")
@require("exc:work")
def add_attachment(eid):
    e = get_or_404(ExceptionRecord, eid)
    f = request.files.get("file")
    if f is None:
        raise ApiError("validation_error", "multipart field 'file' is required", 422)
    name = secure_filename(f.filename or "") or "attachment"
    ext = os.path.splitext(name.lower())[1]
    if ext not in ALLOWED_ATT:
        raise ApiError("unsupported_file", "Allowed attachment types: %s" % ", ".join(sorted(ALLOWED_ATT)), 415)
    data = f.read()
    if not data or len(data) > MAX_ATT:
        raise ApiError("invalid_file", "Attachment must be 1 byte to 5 MB", 413 if data else 422)
    digest = sha256_hex(data)
    base = os.path.join(current_app.config["UPLOAD_DIR"], str(g.org_id), "attachments")
    os.makedirs(base, mode=0o700, exist_ok=True)
    att = Attachment(org_id=g.org_id, exception_id=e.id, filename=name, content_type=(f.mimetype or "application/octet-stream")[:100],
                     size_bytes=len(data), sha256=digest, storage_path="", uploaded_by=g.user.id)
    db.session.add(att)
    db.session.flush()
    path = os.path.join(base, "%d_%s%s" % (att.id, digest[:16], ext))
    with open(path, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)
    att.storage_path = path
    svc.add_event(e, g.user.id, "attachment", payload={"attachment_id": att.id, "sha256": digest})
    audit.log(g.org_id, "exception.attachment_added", "exception", e.id, after={"filename": name, "sha256": digest},
              actor_id=g.user.id, actor_email=g.user.email)
    return jsonify({"id": att.id, "filename": name, "sha256": digest, "size_bytes": len(data)}), 201


@bp.get("/<int:eid>/attachments/<int:aid>")
@require("exc:read")
def download_attachment(eid, aid):
    get_or_404(ExceptionRecord, eid)
    att = get_or_404(Attachment, aid)
    if att.exception_id != eid:
        raise ApiError("not_found", "Attachment not found", 404)
    return send_file(att.storage_path, as_attachment=True, download_name=att.filename,
                     mimetype="application/octet-stream")


@bp.post("/<int:eid>/propose")
@require("exc:propose")
def propose(eid):
    e = svc.lock(eid, g.org_id)
    d = json_body()
    amt = d.get("amount_minor")
    if amt is not None and (not isinstance(amt, int) or isinstance(amt, bool)):
        raise ApiError("validation_error", "amount_minor must be an integer", 422)
    txn_ids = d.get("txn_ids")
    if txn_ids is not None and (not isinstance(txn_ids, list) or not all(isinstance(i, int) for i in txn_ids)):
        raise ApiError("validation_error", "txn_ids must be a list of integers", 422)
    svc.propose(e, g.org, g.user, d.get("action"), d.get("note"), amt, txn_ids)
    return jsonify(exc_dict(e))


@bp.post("/<int:eid>/post")
@require("exc:post")
def post(eid):
    e = svc.lock(eid, g.org_id)
    posting, idem = svc.post(e, g.user)
    return jsonify({"posting_id": posting.id, "idempotent": idem, "exception": exc_dict(e)}), (200 if idem else 201)


@bp.post("/<int:eid>/close")
@require("exc:post")
def close(eid):
    e = svc.lock(eid, g.org_id)
    idem = svc.close(e, g.user)
    return jsonify({"idempotent": idem, "exception": exc_dict(e)})
