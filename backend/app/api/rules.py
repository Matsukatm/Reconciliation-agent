"""Alias / reference-rule suggestions: review & activation by admin/approver only (F14)."""
from flask import Blueprint, g, jsonify
from sqlalchemy import select

from .. import audit, db
from ..models import Alias, RefRule
from ..security import ApiError, actor, require
from ..services import learning

bp = Blueprint("rules", __name__, url_prefix="/api/rules")


def _a(a):
    return {"id": a.id, "alias": a.alias_norm, "canonical": a.canonical_norm, "status": a.status,
            "source_exception_id": a.source_exception_id, "created_at": a.created_at.isoformat()}


def _r(r):
    return {"id": r.id, "ref_a": r.ref_a, "ref_b": r.ref_b, "status": r.status,
            "source_exception_id": r.source_exception_id, "created_at": r.created_at.isoformat()}


@bp.get("/suggestions")
@require("rules:read")
def suggestions():
    al = db.session.execute(select(Alias).where(Alias.org_id == g.org_id).order_by(Alias.id.desc())).scalars().all()
    rr = db.session.execute(select(RefRule).where(RefRule.org_id == g.org_id).order_by(RefRule.id.desc())).scalars().all()
    return jsonify({"aliases": [_a(a) for a in al], "ref_rules": [_r(r) for r in rr]})


@bp.post("/<kind>/<int:rid>/approve")
@require("rules:review")
def approve(kind, rid):
    row = learning.review(kind, rid, True, g.user)
    return jsonify(_a(row) if kind == "alias" else _r(row))


@bp.post("/<kind>/<int:rid>/reject")
@require("rules:review")
def reject(kind, rid):
    row = learning.review(kind, rid, False, g.user)
    return jsonify(_a(row) if kind == "alias" else _r(row))


@bp.post("/<kind>/<int:rid>/deactivate")
@require("rules:review")
def deactivate(kind, rid):
    model = {"alias": Alias, "ref_rule": RefRule}.get(kind)
    if model is None:
        raise ApiError("validation_error", "kind must be alias or ref_rule", 422)
    row = db.session.get(model, rid)
    if row is None or row.org_id != g.org_id:
        raise ApiError("not_found", "Not found", 404)
    if row.status != "active":
        raise ApiError("invalid_state", "Only active rules can be deactivated", 409)
    row.status = "rejected"
    audit.log(g.org_id, "rule.deactivated", kind, row.id, before={"status": "active"}, after={"status": "rejected"}, **actor())
    return jsonify(_a(row) if kind == "alias" else _r(row))
