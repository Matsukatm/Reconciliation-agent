"""Maker-checker approvals (F7)."""
from flask import Blueprint, g, jsonify, request
from sqlalchemy import select

from .. import db
from ..models import Approval, ExceptionRecord
from ..security import ApiError, get_or_404, json_body, paginate, require
from ..serialize import APPR_F, ser
from ..services import exceptions as svc
from .exceptions import exc_dict

bp = Blueprint("approvals", __name__, url_prefix="/api/approvals")


@bp.get("")
@require("exc:read")
def list_approvals():
    q = select(Approval).where(Approval.org_id == g.org_id).order_by(Approval.id.desc())
    st = request.args.get("status")
    if st:
        if st not in ("pending", "approved", "rejected"):
            raise ApiError("validation_error", "unknown status", 422)
        q = q.where(Approval.status == st)
    rows, meta = paginate(q)
    items = []
    for a in rows:
        d = ser(a, *APPR_F)
        e = db.session.get(ExceptionRecord, a.exception_id)
        d["exception_title"], d["exception_type"] = e.title, e.type
        d["can_decide"] = (a.status == "pending" and g.user.role in ("admin", "approver")
                           and not (a.requires_checker and a.maker_id == g.user.id))
        items.append(d)
    return jsonify({"items": items, **meta, "threshold_minor": g.org.maker_checker_threshold_minor})


@bp.post("/<int:aid>/approve")
@require("exc:approve")
def approve(aid):
    a = get_or_404(Approval, aid)
    e = svc.lock(a.exception_id, g.org_id)
    svc.approve(e, g.user, json_body().get("note", "") if request.data else "")
    return jsonify(exc_dict(e))


@bp.post("/<int:aid>/reject")
@require("exc:approve")
def reject(aid):
    a = get_or_404(Approval, aid)
    e = svc.lock(a.exception_id, g.org_id)
    svc.reject(e, g.user, json_body().get("note", ""))
    return jsonify(exc_dict(e))
