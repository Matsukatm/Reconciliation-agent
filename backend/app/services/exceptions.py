"""F5-F7: exception detection/classification, lifecycle, maker-checker and posting.

Lifecycle (server-side guarded, every transition recorded in the immutable exception_events table):
    open -> assigned -> proposed -> approved -> posted -> closed
    open/assigned -> proposed (propose a resolution)   proposed -> open|assigned (rejected by checker)
Maker-checker: a proposal of action adjustment|write_off whose amount >= org threshold requires a checker who is NOT
the maker. Posting is idempotent: UNIQUE(postings.exception_id) + status guards + row lock.
"""
from collections import defaultdict
from datetime import timedelta
from difflib import SequenceMatcher

from sqlalchemy import or_, select

from .. import audit, db
from ..models import (Approval, ExceptionComment, ExceptionEvent, ExceptionRecord, Posting, Source, Transaction, User,
                      utcnow)
from ..security import ApiError
from ..utils import norm_ref, norm_text
from . import matching, webhooks

ACTIONS = ("match_manual", "adjustment", "write_off", "dismiss")
TRANSITIONS = {"open": {"assigned", "proposed"}, "assigned": {"assigned", "proposed", "open"},
               "proposed": {"approved", "open", "assigned"}, "approved": {"posted"}, "posted": {"closed"}, "closed": set()}
OPEN_STATES = ("open", "assigned", "proposed", "approved")


def add_event(exc, actor_id, event_type, from_status=None, to_status=None, payload=None):
    db.session.add(ExceptionEvent(org_id=exc.org_id, exception_id=exc.id, actor_id=actor_id, event_type=event_type,
                                  from_status=from_status, to_status=to_status, payload_json=payload or {}))


def _set_status(exc, to, actor_id, payload=None, event="status_changed"):
    frm = exc.status
    if to not in TRANSITIONS.get(frm, set()):
        raise ApiError("invalid_transition", "Cannot move exception from %s to %s" % (frm, to), 409)
    exc.status = to
    exc.updated_at = utcnow()
    add_event(exc, actor_id, event, frm, to, payload)
    webhooks.emit(exc.org_id, "exception.status_changed", {"exception_id": exc.id, "from": frm, "to": to})


def lock(exc_id, org_id):
    e = db.session.execute(select(ExceptionRecord).where(ExceptionRecord.id == exc_id, ExceptionRecord.org_id == org_id)
                           .with_for_update()).scalar_one_or_none()
    if e is None:
        raise ApiError("not_found", "Exception not found", 404)
    return e


# ------------------------------------------------------------------ detection
def _new(org, now, existing_keys, type_, t, rel, amount, title, detail, key, is_demo=False):
    if key in existing_keys:
        return None
    existing_keys.add(key)
    e = ExceptionRecord(org_id=org.id, dedupe_key=key, type=type_, status="open", txn_id=t.id if t else None,
                        related_txn_id=rel.id if rel else None, amount_minor=amount,
                        currency=(t or rel).currency if (t or rel) else org.currency, title=title[:300], detail=detail,
                        due_at=now + timedelta(hours=org.sla_hours), is_demo=org.is_demo, created_at=now, updated_at=now)
    db.session.add(e)
    db.session.flush()
    add_event(e, None, "created", None, "open", {"type": type_})
    audit.log(org.id, "exception.created", "exception", e.id, after={"type": type_, "txn_id": e.txn_id,
                                                                  "related_txn_id": e.related_txn_id,
                                                                  "amount_minor": amount})
    webhooks.emit(org.id, "exception.created", {"exception_id": e.id, "type": type_, "amount_minor": amount})
    return e


def detect_exceptions(org, now=None):
    """Classify unmatched transactions into the approved taxonomy. Idempotent (dedupe keys)."""
    now = now or utcnow()
    cfg = matching.settings_for(org)
    ctx = matching.Ctx(org, cfg, None)
    stype = {s.id: s.source_type for s in db.session.execute(select(Source).where(Source.org_id == org.id)).scalars()}
    txns = db.session.execute(select(Transaction).where(Transaction.org_id == org.id,
                                                        Transaction.reconciliation_status == "unmatched")
                              .order_by(Transaction.id)).scalars().all()
    existing_keys = {k for (k,) in db.session.execute(select(ExceptionRecord.dedupe_key).where(
        ExceptionRecord.org_id == org.id)).all()}
    covered = set()
    for e in db.session.execute(select(ExceptionRecord).where(ExceptionRecord.org_id == org.id,
                                                              ExceptionRecord.status.in_(OPEN_STATES))).scalars():
        covered.update(x for x in (e.txn_id, e.related_txn_id) if x)
    L = [t for t in txns if stype.get(t.source_id) == "ledger"]
    E = [t for t in txns if stype.get(t.source_id) != "ledger"]
    made = []
    used = set(covered)

    def mk(type_, t, rel, amount, title, detail, key):
        e = _new(org, now, existing_keys, type_, t, rel, amount, title, detail, key)
        used.add(t.id)
        if rel:
            used.add(rel.id)
        if e:
            made.append(e)

    for t in txns:  # reversals and fees keep their own class
        if t.id in used:
            continue
        if t.kind == "reversal":
            mk("reversal", t, None, t.amount_minor, "Reversal %s" % (t.ext_ref or t.id), {"narration": t.narration[:200]}, "txn:%d" % t.id)
        elif t.kind == "fee":
            mk("fee_mismatch", t, None, t.amount_minor, "Fee/charge without ledger counterpart %s" % (t.ext_ref or t.id),
               {"narration": t.narration[:200]}, "txn:%d" % t.id)
    by_ref_e = defaultdict(list)
    for e in E:
        if ctx.ref(e) and e.id not in used:
            by_ref_e[ctx.ref(e)].append(e)
    for l in L:  # same reference, different amount -> amount_mismatch ; same ref+amount far apart in time -> timing
        if l.id in used or not ctx.ref(l):
            continue
        for e in by_ref_e.get(ctx.ref(l), []):
            if e.id in used or e.currency != l.currency:
                continue
            a, b = sorted((l, e), key=lambda x: x.id)
            if e.amount_minor != l.amount_minor:
                mk("amount_mismatch", a, b, e.amount_minor - l.amount_minor,
                   "Amount mismatch on reference %s" % ctx.ref(l),
                   {"ledger_amount_minor": l.amount_minor, "external_amount_minor": e.amount_minor,
                    "difference_minor": e.amount_minor - l.amount_minor}, "pair:%d:%d:amount_mismatch" % (a.id, b.id))
                break
            if ctx.days(l, e) > cfg["timing_days"]:
                mk("timing", a, b, l.amount_minor, "Timing difference on reference %s" % ctx.ref(l),
                   {"days_apart": ctx.days(l, e)}, "pair:%d:%d:timing" % (a.id, b.id))
                break
    # duplicates within one source: same exact reference+amount already present with a lower id (matched or not)
    refs = {t.ext_ref for t in txns if t.ext_ref and t.id not in used}
    earlier = {}
    if refs:
        for tid, sid, ref, amt in db.session.execute(select(Transaction.id, Transaction.source_id, Transaction.ext_ref,
                                                            Transaction.amount_minor).where(
                Transaction.org_id == org.id, Transaction.ext_ref.in_(refs),
                Transaction.reconciliation_status != "excluded").order_by(Transaction.id)).all():
            earlier.setdefault((sid, ref, amt), tid)
    for t in txns:
        if t.id in used or not t.ext_ref:
            continue
        first = earlier.get((t.source_id, t.ext_ref, t.amount_minor))
        if first is not None and first < t.id:
            mk("duplicate", t, db.session.get(Transaction, first), t.amount_minor,
               "Possible duplicate of transaction %d" % first, {"original_id": first},
               "pair:%d:%d:duplicate" % (first, t.id))
    groups = defaultdict(list)  # reference-less duplicates (same counterparty, amount, day) among unmatched
    for t in txns:
        if t.id in used or ctx.ref(t) or not ctx.cp(t):
            continue
        groups[(t.source_id, ctx.cp(t), t.amount_minor, ctx.ldate(t))].append(t)
    for lst in groups.values():
        for dup in lst[1:]:
            if dup.id not in used:
                mk("duplicate", dup, lst[0], dup.amount_minor, "Possible duplicate of transaction %d" % lst[0].id,
                   {"original_id": lst[0].id}, "pair:%d:%d:duplicate" % (lst[0].id, dup.id))
    for l in L:  # wrong reference: amount+date agree, references nearly equal
        if l.id in used or not norm_ref(l.ext_ref):
            continue
        for e in E:
            if e.id in used or e.currency != l.currency or e.amount_minor != l.amount_minor or not norm_ref(e.ext_ref):
                continue
            if ctx.days(l, e) <= cfg["date_window_days"]:
                sim = int(SequenceMatcher(None, norm_ref(l.ext_ref), norm_ref(e.ext_ref)).ratio() * 100)
                if sim >= 75 and norm_ref(l.ext_ref) != norm_ref(e.ext_ref):
                    a, b = sorted((l, e), key=lambda x: x.id)
                    mk("wrong_reference", a, b, 0, "Reference differs: %s vs %s" % (l.ext_ref, e.ext_ref),
                       {"ledger_ref": l.ext_ref, "external_ref": e.ext_ref, "similarity": sim},
                       "pair:%d:%d:wrong_reference" % (a.id, b.id))
                    break
    for t in txns:
        if t.id not in used:
            side = "ledger" if stype.get(t.source_id) == "ledger" else "statement"
            mk("unmatched", t, None, t.amount_minor, "Unmatched %s item %s" % (side, t.ext_ref or t.id),
               {"side": side, "narration": t.narration[:200]}, "txn:%d" % t.id)

    # auto-close open exceptions whose transactions have since been matched
    closed = 0
    for e in db.session.execute(select(ExceptionRecord).where(ExceptionRecord.org_id == org.id,
                                                              ExceptionRecord.status.in_(("open", "assigned")),
                                                              ExceptionRecord.txn_id.is_not(None))).scalars():
        ids = [i for i in (e.txn_id, e.related_txn_id) if i]
        sts = [db.session.get(Transaction, i).reconciliation_status for i in ids]
        if sts and all(s in ("matched", "resolved") for s in sts):
            frm = e.status
            e.status, e.closed_at, e.updated_at = "closed", now, now
            add_event(e, None, "auto_closed", frm, "closed", {"reason": "transactions matched"})
            closed += 1
    return {"created": len(made), "auto_closed": closed, "ids": [e.id for e in made]}


def reconcile(org, actor_id=None, now=None):
    """Full workflow: match, then classify leftovers."""
    run, stats = matching.run_matching(org, actor_id=actor_id, now=now)
    ex = detect_exceptions(org, now=now)
    stats = dict(stats, exceptions_created=ex["created"], exceptions_auto_closed=ex["auto_closed"])
    run.stats_json = stats
    return run, stats


# ------------------------------------------------------------------ lifecycle
def assign(exc, assignee_id, user):
    if exc.status not in ("open", "assigned"):
        raise ApiError("invalid_transition", "Only open or assigned exceptions can be (re)assigned", 409)
    u = db.session.get(User, assignee_id)
    if u is None or u.org_id != exc.org_id or not u.is_active or u.role == "auditor":
        raise ApiError("validation_error", "Assignee must be an active, non-auditor user of this organisation", 422)
    prev = exc.assignee_id
    exc.assignee_id = u.id
    _set_status(exc, "assigned", user.id, {"assignee_id": u.id, "previous_assignee_id": prev}, event="assigned")
    audit.log(exc.org_id, "exception.assigned", "exception", exc.id, before={"assignee_id": prev},
              after={"assignee_id": u.id}, actor_id=user.id, actor_email=user.email)


def comment(exc, body, user):
    body = (body or "").strip()
    if not body or len(body) > 4000:
        raise ApiError("validation_error", "Comment must be 1-4000 characters", 422)
    c = ExceptionComment(org_id=exc.org_id, exception_id=exc.id, user_id=user.id, body=body)
    db.session.add(c)
    db.session.flush()
    add_event(exc, user.id, "comment", payload={"comment_id": c.id})
    return c


def propose(exc, org, user, action, note, amount_minor=None, txn_ids=None):
    if exc.status not in ("open", "assigned"):
        raise ApiError("invalid_transition", "Only open or assigned exceptions can receive a proposal", 409)
    if action not in ACTIONS:
        raise ApiError("validation_error", "action must be one of %s" % ", ".join(ACTIONS), 422)
    note = (note or "").strip()
    if not note:
        raise ApiError("validation_error", "A justification note is required", 422)
    amount = abs(int(amount_minor)) if amount_minor is not None else abs(exc.amount_minor)
    proposal = {"action": action, "amount_minor": amount, "note": note[:2000]}
    if action == "match_manual":
        ids = sorted({i for i in (txn_ids or [])})
        if len(ids) < 2:
            raise ApiError("validation_error", "match_manual needs txn_ids (2 or more transactions)", 422)
        for i in ids:
            t = db.session.get(Transaction, i)
            if t is None or t.org_id != org.id:
                raise ApiError("validation_error", "Unknown transaction %s" % i, 422)
        proposal["txn_ids"] = ids
    requires_checker = action in ("adjustment", "write_off") and amount >= org.maker_checker_threshold_minor
    exc.proposal_json = proposal
    db.session.add(Approval(org_id=exc.org_id, exception_id=exc.id, maker_id=user.id, action=action, amount_minor=amount,
                            requires_checker=requires_checker, status="pending", note=note[:2000]))
    _set_status(exc, "proposed", user.id, {"action": action, "amount_minor": amount, "requires_checker": requires_checker},
                event="proposed")
    audit.log(exc.org_id, "exception.proposed", "exception", exc.id, after=dict(proposal, requires_checker=requires_checker),
              actor_id=user.id, actor_email=user.email)
    return proposal


def _pending(exc):
    a = db.session.execute(select(Approval).where(Approval.exception_id == exc.id, Approval.status == "pending")
                           .with_for_update()).scalar_one_or_none()
    if a is None:
        raise ApiError("invalid_state", "No pending approval for this exception", 409)
    return a


def approve(exc, user, note=""):
    if exc.status != "proposed":
        raise ApiError("invalid_transition", "Exception is not awaiting approval", 409)
    a = _pending(exc)
    if a.requires_checker and a.maker_id == user.id:
        raise ApiError("maker_checker_violation", "Maker and checker must be different users for this amount", 403)
    a.status, a.checker_id, a.decided_at, a.decision_note = "approved", user.id, utcnow(), (note or "")[:2000]
    _set_status(exc, "approved", user.id, {"approval_id": a.id}, event="approved")
    audit.log(exc.org_id, "exception.approved", "exception", exc.id, after={"approval_id": a.id, "maker_id": a.maker_id,
                                                                        "checker_id": user.id, "amount_minor": a.amount_minor},
              actor_id=user.id, actor_email=user.email)
    return a


def reject(exc, user, note):
    if exc.status != "proposed":
        raise ApiError("invalid_transition", "Exception is not awaiting approval", 409)
    if not (note or "").strip():
        raise ApiError("validation_error", "A rejection reason is required", 422)
    a = _pending(exc)
    a.status, a.checker_id, a.decided_at, a.decision_note = "rejected", user.id, utcnow(), note.strip()[:2000]
    exc.proposal_json = None
    exc.status = "assigned" if exc.assignee_id else "open"
    exc.updated_at = utcnow()
    add_event(exc, user.id, "rejected", "proposed", exc.status, {"approval_id": a.id, "reason": note.strip()[:500]})
    audit.log(exc.org_id, "exception.rejected", "exception", exc.id, after={"approval_id": a.id, "reason": note.strip()[:500]},
              actor_id=user.id, actor_email=user.email)


def post(exc, user):
    """Execute the approved resolution once. Repeat calls return the existing posting (idempotent)."""
    existing = db.session.execute(select(Posting).where(Posting.exception_id == exc.id)).scalar_one_or_none()
    if existing:
        return existing, True
    if exc.status != "approved":
        raise ApiError("invalid_transition", "Only approved exceptions can be posted", 409)
    a = db.session.execute(select(Approval).where(Approval.exception_id == exc.id, Approval.status == "approved")
                           .order_by(Approval.id.desc())).scalars().first()
    if a is None:
        raise ApiError("invalid_state", "No approval found", 409)
    p = exc.proposal_json or {}
    ids = [i for i in (exc.txn_id, exc.related_txn_id) if i]
    if a.action == "match_manual":
        group = matching.create_manual_group(exc.org_id, p["txn_ids"], user.id, user.email, p.get("note", ""))
        from . import learning
        learning.suggest_from_exception(exc, p["txn_ids"])
    else:
        for i in ids:
            t = db.session.get(Transaction, i)
            if t.reconciliation_status == "unmatched":
                t.reconciliation_status = "resolved" if a.action != "dismiss" else "excluded"
    posting = Posting(org_id=exc.org_id, exception_id=exc.id, approval_id=a.id, action=a.action,
                      amount_minor=a.amount_minor, currency=exc.currency, posted_by=user.id)
    db.session.add(posting)
    db.session.flush()
    _set_status(exc, "posted", user.id, {"posting_id": posting.id, "action": a.action}, event="posted")
    audit.log(exc.org_id, "exception.posted", "exception", exc.id,
              after={"posting_id": posting.id, "action": a.action, "amount_minor": a.amount_minor},
              actor_id=user.id, actor_email=user.email)
    return posting, False


def close(exc, user):
    if exc.status == "closed":
        return True
    _set_status(exc, "closed", user.id, event="closed")
    exc.closed_at = utcnow()
    audit.log(exc.org_id, "exception.closed", "exception", exc.id, actor_id=user.id, actor_email=user.email)
    return False
