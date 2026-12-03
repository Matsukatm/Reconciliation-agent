"""F14 learning loop. Approved resolutions / confirmed fuzzy matches create *suggestions* only.
A suggestion has NO effect on matching until an admin/approver activates it (status 'active')."""
from sqlalchemy import select

from .. import audit, db
from ..models import Alias, RefRule, Transaction
from ..security import ApiError
from ..utils import norm_ref, norm_text


def _suggest_pair(org_id, ledger_txn, ext_txn, exception_id=None):
    out = []
    a, b = norm_text(ledger_txn.counterparty), norm_text(ext_txn.counterparty)
    if a and b and a != b:
        exists = db.session.execute(select(Alias.id).where(Alias.org_id == org_id, Alias.alias_norm == b)).first()
        if not exists:
            row = Alias(org_id=org_id, alias_norm=b, canonical_norm=a, status="suggested", source_exception_id=exception_id)
            db.session.add(row)
            out.append(("alias", row))
    ra, rb = norm_ref(ledger_txn.ext_ref), norm_ref(ext_txn.ext_ref)
    if ra and rb and ra != rb:
        exists = db.session.execute(select(RefRule.id).where(RefRule.org_id == org_id, RefRule.ref_a == ra,
                                                              RefRule.ref_b == rb)).first()
        if not exists:
            row = RefRule(org_id=org_id, ref_a=ra, ref_b=rb, status="suggested", source_exception_id=exception_id)
            db.session.add(row)
            out.append(("ref_rule", row))
    return out


def _split_sides(txn_ids, org_id):
    from ..models import Source
    stype = {s.id: s.source_type for s in db.session.execute(select(Source).where(Source.org_id == org_id)).scalars()}
    txns = [db.session.get(Transaction, i) for i in txn_ids]
    L = [t for t in txns if t and stype.get(t.source_id) == "ledger"]
    E = [t for t in txns if t and stype.get(t.source_id) != "ledger"]
    return L, E


def suggest_from_group(group):
    ids = group.evidence_json.get("ledger_ids", []) + group.evidence_json.get("external_ids", [])
    L, E = _split_sides(ids, group.org_id)
    if len(L) == 1 and len(E) == 1:
        return _suggest_pair(group.org_id, L[0], E[0])
    return []


def suggest_from_exception(exc, txn_ids):
    L, E = _split_sides(txn_ids, exc.org_id)
    if len(L) == 1 and len(E) == 1:
        return _suggest_pair(exc.org_id, L[0], E[0], exception_id=exc.id)
    return []


def review(kind, ident, approve, user):
    model = {"alias": Alias, "ref_rule": RefRule}.get(kind)
    if model is None:
        raise ApiError("validation_error", "kind must be alias or ref_rule", 422)
    row = db.session.get(model, ident)
    if row is None or row.org_id != user.org_id:
        raise ApiError("not_found", "Suggestion not found", 404)
    if row.status != "suggested":
        raise ApiError("invalid_state", "Only suggested items can be reviewed", 409)
    row.status, row.reviewed_by = ("active" if approve else "rejected"), user.id
    audit.log(user.org_id, "rule.%s" % ("activated" if approve else "rejected"), kind, row.id,
              before={"status": "suggested"}, after={"status": row.status}, actor_id=user.id, actor_email=user.email)
    return row
