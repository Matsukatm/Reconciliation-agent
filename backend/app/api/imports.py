"""Import batches (F1/F3) and transaction browsing."""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, jsonify, request
from sqlalchemy import or_, select

from .. import db
from ..models import ImportBatch, RawRow, Source, Transaction
from ..security import ApiError, actor, get_or_404, paginate, require
from ..serialize import BATCH_F, TXN_F, ser
from ..services import ingestion

bp = Blueprint("imports", __name__, url_prefix="/api")


@bp.post("/imports")
@require("imports:write")
def upload():
    f = request.files.get("file")
    if f is None:
        raise ApiError("validation_error", "multipart field 'file' is required", 422)
    try:
        sid = int(request.form.get("source_id", ""))
    except ValueError:
        raise ApiError("validation_error", "source_id is required", 422)
    source = get_or_404(Source, sid)
    summary = ingestion.import_file(g.org_id, source, g.user.id, f.filename or "upload", f.read(),
                                    is_demo=g.org.is_demo, actor_email=g.user.email)
    return jsonify(summary), (200 if summary["duplicate_file"] else 201)


@bp.get("/imports")
@require("imports:read")
def list_imports():
    q = select(ImportBatch).where(ImportBatch.org_id == g.org_id).order_by(ImportBatch.id.desc())
    if request.args.get("source_id"):
        q = q.where(ImportBatch.source_id == request.args.get("source_id", type=int))
    rows, meta = paginate(q)
    return jsonify({"items": [ser(b, *BATCH_F) for b in rows], **meta})


@bp.get("/imports/<int:bid>")
@require("imports:read")
def get_import(bid):
    b = get_or_404(ImportBatch, bid)
    return jsonify(ser(b, *BATCH_F))


@bp.get("/imports/<int:bid>/rows")
@require("imports:read")
def import_rows(bid):
    get_or_404(ImportBatch, bid)
    q = select(RawRow).where(RawRow.org_id == g.org_id, RawRow.batch_id == bid).order_by(RawRow.row_number)
    if request.args.get("errors_only") in ("1", "true"):
        q = q.where(RawRow.error.is_not(None))
    rows, meta = paginate(q, default=100, maximum=500)
    return jsonify({"items": [{"row_number": r.row_number, "raw": r.raw_json, "error": r.error} for r in rows], **meta})


def _txn_query(org_id):
    q = select(Transaction).where(Transaction.org_id == org_id)
    a = request.args
    if a.get("source_id"):
        q = q.where(Transaction.source_id == a.get("source_id", type=int))
    if a.get("batch_id"):
        q = q.where(Transaction.batch_id == a.get("batch_id", type=int))
    if a.get("status"):
        q = q.where(Transaction.reconciliation_status == a.get("status"))
    if a.get("q"):
        like = "%" + a["q"].replace("%", "").replace("_", "")[:80] + "%"
        q = q.where(or_(Transaction.ext_ref.ilike(like), Transaction.narration.ilike(like),
                        Transaction.counterparty.ilike(like), Transaction.account_ref.ilike(like)))
    try:
        if a.get("date_from"):
            q = q.where(Transaction.occurred_at >= datetime.fromisoformat(a["date_from"]).replace(tzinfo=timezone.utc))
        if a.get("date_to"):
            q = q.where(Transaction.occurred_at < datetime.fromisoformat(a["date_to"]).replace(tzinfo=timezone.utc) + timedelta(days=1))
    except ValueError:
        raise ApiError("validation_error", "date_from/date_to must be ISO dates (YYYY-MM-DD)", 422)
    if a.get("min_amount"):
        q = q.where(Transaction.amount_minor >= a.get("min_amount", type=int))
    if a.get("max_amount"):
        q = q.where(Transaction.amount_minor <= a.get("max_amount", type=int))
    return q.order_by(Transaction.occurred_at.desc(), Transaction.id.desc())


@bp.get("/transactions")
@require("txn:read")
def list_transactions():
    rows, meta = paginate(_txn_query(g.org_id))
    return jsonify({"items": [ser(t, *TXN_F) for t in rows], **meta})


@bp.get("/transactions/<int:tid>")
@require("txn:read")
def get_transaction(tid):
    t = get_or_404(Transaction, tid)
    d = ser(t, *TXN_F)
    d["raw_json"] = t.raw_json
    return jsonify(d)
