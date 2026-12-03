"""Reconciliation runs and match results (F4, F11, F12)."""
from flask import Blueprint, g, jsonify, request
from sqlalchemy import select

from .. import db
from ..models import MatchGroup, ReconRun, Transaction
from ..security import ApiError, get_or_404, json_body, paginate, require
from ..serialize import TXN_F, ser
from ..services import exceptions as exc_svc, matching

bp = Blueprint("reconciliation", __name__, url_prefix="/api")


def _group_dict(m, with_txns=False):
    d = {"id": m.id, "run_id": m.run_id, "stage": m.stage, "rule_id": m.rule_id, "match_type": m.match_type,
         "score": m.score, "status": m.status, "evidence": m.evidence_json, "decided_by": m.decided_by,
         "created_at": m.created_at.isoformat(),
         "legs": [{"transaction_id": l.transaction_id, "side": l.side, "active": l.active} for l in m.legs]}
    if with_txns:
        ids = [l.transaction_id for l in m.legs]
        rows = db.session.execute(select(Transaction).where(Transaction.org_id == m.org_id, Transaction.id.in_(ids))
                                  .order_by(Transaction.id)).scalars().all()
        d["transactions"] = [ser(t, *TXN_F) for t in rows]
    return d


@bp.post("/reconciliation/run")
@require("recon:run")
def run():
    run_, stats = exc_svc.reconcile(g.org, actor_id=g.user.id)
    return jsonify({"run_id": run_.id, "stats": stats}), 201


@bp.get("/reconciliation/runs")
@require("recon:read")
def runs():
    q = select(ReconRun).where(ReconRun.org_id == g.org_id).order_by(ReconRun.id.desc())
    rows, meta = paginate(q, default=20)
    return jsonify({"items": [{"id": r.id, "started_at": r.started_at.isoformat(), "finished_at":
                               r.finished_at.isoformat() if r.finished_at else None, "stats": r.stats_json,
                               "triggered_by": r.triggered_by} for r in rows], **meta})


@bp.get("/matches")
@require("recon:read")
def matches():
    q = select(MatchGroup).where(MatchGroup.org_id == g.org_id).order_by(MatchGroup.id.desc())
    a = request.args
    if a.get("status"):
        q = q.where(MatchGroup.status == a["status"])
    if a.get("stage"):
        q = q.where(MatchGroup.stage == a.get("stage", type=int))
    if a.get("match_type"):
        q = q.where(MatchGroup.match_type == a["match_type"])
    rows, meta = paginate(q)
    return jsonify({"items": [_group_dict(m) for m in rows], **meta})


@bp.get("/matches/<int:mid>")
@require("recon:read")
def match_detail(mid):
    return jsonify(_group_dict(get_or_404(MatchGroup, mid), with_txns=True))


@bp.post("/matches/<int:mid>/confirm")
@require("match:confirm")
def confirm(mid):
    m = get_or_404(MatchGroup, mid)
    matching.confirm_proposal(m, g.user)
    return jsonify(_group_dict(m))


@bp.post("/matches/<int:mid>/reject")
@require("match:confirm")
def reject(mid):
    m = get_or_404(MatchGroup, mid)
    matching.reject_proposal(m, g.user)
    return jsonify(_group_dict(m))


@bp.post("/matches/<int:mid>/invalidate")
@require("match:invalidate")
def invalidate(mid):
    m = get_or_404(MatchGroup, mid)
    reason = str(json_body().get("reason", "")).strip()
    if not reason:
        raise ApiError("validation_error", "A reason is required", 422)
    matching.invalidate_group(m, g.user, reason)
    return jsonify(_group_dict(m))
