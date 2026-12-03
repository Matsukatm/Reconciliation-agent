"""Employer check-off reconciliation (F17)."""
from flask import Blueprint, g, jsonify, request
from sqlalchemy import select

from .. import audit, db
from ..models import CheckOffExpected, CheckOffRemittance
from ..security import ApiError, actor, json_body, paginate, require
from ..services import checkoff

bp = Blueprint("checkoffs", __name__, url_prefix="/api/checkoffs")


def _rem(r):
    return {"id": r.id, "employer_ref": r.employer_ref, "period": r.period, "received_minor": r.received_minor,
            "txn_id": r.txn_id, "reference": r.reference}


@bp.post("/expected")
@require("checkoff:write")
def upload_expected():
    f = request.files.get("file")
    if f is None:
        raise ApiError("validation_error", "multipart field 'file' (CSV) is required", 422)
    data = f.read()
    if not data or len(data) > 5 * 1024 * 1024:
        raise ApiError("invalid_file", "CSV must be 1 byte to 5 MB", 422)
    res = checkoff.import_expected(g.org, data, is_demo=g.org.is_demo)
    audit.log(g.org_id, "checkoff.expected_imported", "checkoff", "", after={k: res[k] for k in ("accepted", "duplicates", "rejected")}, **actor())
    return jsonify(res), 201


@bp.get("/expected")
@require("checkoff:read")
def list_expected():
    q = select(CheckOffExpected).where(CheckOffExpected.org_id == g.org_id).order_by(CheckOffExpected.id.desc())
    if request.args.get("period"):
        q = q.where(CheckOffExpected.period == checkoff.check_period(request.args["period"]))
    rows, meta = paginate(q, default=100, maximum=500)
    return jsonify({"items": [{"id": r.id, "employer_ref": r.employer_ref, "employer_name": r.employer_name,
                               "employee_ref": r.employee_ref, "period": r.period, "expected_minor": r.expected_minor}
                              for r in rows], **meta})


@bp.post("/remittances")
@require("checkoff:write")
def add_remittance():
    d = json_body()
    r = checkoff.add_remittance(g.org, d.get("employer_ref"), d.get("period"), d.get("txn_id"), d.get("amount_minor"),
                                d.get("reference", ""), is_demo=g.org.is_demo)
    audit.log(g.org_id, "checkoff.remittance_added", "checkoff_remittance", r.id,
              after={"employer_ref": r.employer_ref, "period": r.period, "received_minor": r.received_minor, "txn_id": r.txn_id}, **actor())
    return jsonify(_rem(r)), 201


@bp.get("/remittances")
@require("checkoff:read")
def list_remittances():
    q = select(CheckOffRemittance).where(CheckOffRemittance.org_id == g.org_id).order_by(CheckOffRemittance.id.desc())
    rows, meta = paginate(q)
    return jsonify({"items": [_rem(r) for r in rows], **meta})


@bp.post("/auto-link")
@require("checkoff:write")
def auto_link():
    d = json_body()
    made = checkoff.auto_link(g.org, d.get("employer_ref") or "", d.get("period"))
    audit.log(g.org_id, "checkoff.auto_linked", "checkoff", "", after={"employer_ref": d.get("employer_ref"), "period": d.get("period"),
                                                                       "linked": len(made)}, **actor())
    return jsonify({"linked": len(made), "items": [_rem(r) for r in made]})


@bp.get("/summary")
@require("checkoff:read")
def summary():
    rows = checkoff.compare(g.org, request.args.get("period"))
    return jsonify({"currency": g.org.currency, "items": rows,
                    "totals": {"expected_minor": sum(r["expected_minor"] for r in rows),
                               "received_minor": sum(r["received_minor"] for r in rows),
                               "variance_minor": sum(r["variance_minor"] for r in rows)}})


@bp.post("/raise-exceptions")
@require("checkoff:write")
def raise_exceptions():
    made = checkoff.raise_exceptions(g.org)
    return jsonify({"created": len(made), "exception_ids": [e.id for e in made]}), 201
