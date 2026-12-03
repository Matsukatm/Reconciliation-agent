"""F4 / F11 / F12 matching engine.

Two sides are reconciled: LEDGER (internal expected records) vs EXTERNAL (bank / M-Pesa statements). Signed amounts
must agree (money-in is positive on both sides). Stages run in order; every transaction can belong to at most one
active match leg (partial unique index) so a transaction can never be matched twice.

  S0 REF_EXACT        same normalised reference (+ active ref-equivalence rules), same amount & currency, dates
                      within `timing_days`.                                                          -> confirmed
  S1 COMPOSITE_EXACT  same amount, currency and local date, and same counterparty (alias-aware) or account.  -> confirmed
  S2 TOLERANCE        |amount diff| <= amount_tolerance_minor and |date diff| <= date_window_days; best candidate by
                      (amount diff, day diff, id)  [documented deterministic tie-break]. Candidates whose named
                      counterparties are clearly different (similarity < 40, no shared account) are excluded.  -> confirmed
  S3 SPLIT            one-to-many / many-to-one: a target sums (within tolerance) from 2..split_max_legs transactions on
                      the other side sharing counterparty/account, within the date window. First combination found in
                      (size, id-order) order wins.                                                       -> confirmed
  S4 FUZZY            name/narration/reference similarity + aliases for equal-amount pairs inside fuzzy window.
                      PROPOSAL ONLY (status 'proposed'); a human must confirm.                           -> proposed

Reruns are safe: only `unmatched` transactions are considered, confirmed matches persist, rejected fuzzy pairs are not
proposed again, and groups can be invalidated (transactions return to `unmatched`) with an audit entry.
"""
import itertools
from bisect import bisect_left, bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .. import audit, db
from ..models import Alias, MatchGroup, MatchLeg, ReconRun, RefRule, Source, Transaction, utcnow
from ..security import ApiError
from ..utils import norm_ref, norm_text

DEFAULTS = {"date_window_days": 3, "timing_days": 5, "amount_tolerance_minor": 0, "fuzzy_threshold": 60,
            "fuzzy_window_days": 7, "split_max_legs": 4, "split_pool_size": 20}


def settings_for(org):
    s = dict(DEFAULTS)
    s.update((org.settings or {}).get("matching", {}))
    return s


class Ctx:
    def __init__(self, org, cfg, run):
        self.org, self.cfg, self.run = org, cfg, run
        self.tz = ZoneInfo(org.timezone)
        self.used = set()
        self.stats = defaultdict(int)
        self.aliases, self.refmap, self.rejected = {}, {}, set()
        self._ld = {}

    def ldate(self, t):
        d = self._ld.get(t.id)
        if d is None:
            d = self._ld[t.id] = t.occurred_at.astimezone(self.tz).date()
        return d

    def days(self, a, b):
        return abs((self.ldate(a) - self.ldate(b)).days)

    def cp(self, t):
        n = norm_text(t.counterparty)
        return self.aliases.get(n, n)

    def acct(self, t):
        return norm_ref(t.account_ref)

    def ref(self, t):
        r = norm_ref(t.ext_ref)
        return self.refmap.get(r, r)

    def party_conflict(self, a, b):
        """True when both sides name a counterparty and the names are clearly different (and accounts don't agree)."""
        ca, cb = self.cp(a), self.cp(b)
        if not ca or not cb or self.party_match(a, b):
            return False
        return _sim(ca, cb) < 40

    def party_match(self, a, b):
        ca, cb = self.cp(a), self.cp(b)
        if ca and ca == cb:
            return "counterparty"
        aa, ab = self.acct(a), self.acct(b)
        if aa and aa == ab:
            return "account"
        return None


def _group(ctx, stage, rule, score, evidence, ledger, external, status="confirmed", match_type="one_to_one"):
    ids = sorted(t.id for t in ledger + external)
    g = MatchGroup(org_id=ctx.org.id, run_id=ctx.run.id if ctx.run else None, stage=stage, rule_id=rule, score=int(score),
                   status=status, match_type=match_type, pair_key="-".join(map(str, ids)),
                   evidence_json=dict(evidence, ledger_ids=sorted(t.id for t in ledger),
                                      external_ids=sorted(t.id for t in external),
                                      ledger_sum=sum(t.amount_minor for t in ledger),
                                      external_sum=sum(t.amount_minor for t in external)))
    db.session.add(g)
    db.session.flush()
    for t, side in [(t, "ledger") for t in ledger] + [(t, "external") for t in external]:
        db.session.add(MatchLeg(org_id=ctx.org.id, group_id=g.id, transaction_id=t.id, side=side, active=True))
        t.reconciliation_status = "matched" if status == "confirmed" else "proposed"
        ctx.used.add(t.id)
    ctx.stats["stage%d_%s" % (stage, status)] += 1
    return g


# ------------------------------------------------------------------ stages
def stage0(ctx, L, E):
    idx = defaultdict(list)
    for e in E:
        r = ctx.ref(e)
        if r:
            idx[r].append(e)
    for l in L:
        if l.id in ctx.used:
            continue
        r = ctx.ref(l)
        if not r:
            continue
        c = [e for e in idx.get(r, []) if e.id not in ctx.used and e.currency == l.currency
             and e.amount_minor == l.amount_minor and ctx.days(l, e) <= ctx.cfg["timing_days"]]
        if c:
            e = min(c, key=lambda x: (ctx.days(l, x), x.id))
            _group(ctx, 0, "S0_REF_EXACT", 100, {"criteria": {"reference": r, "amount_minor": l.amount_minor,
                                                             "date_diff_days": ctx.days(l, e)}}, [l], [e])


def stage1(ctx, L, E):
    idx = defaultdict(list)
    for e in E:
        idx[(e.currency, e.amount_minor, ctx.ldate(e))].append(e)
    for l in L:
        if l.id in ctx.used:
            continue
        for e in idx.get((l.currency, l.amount_minor, ctx.ldate(l)), []):
            if e.id in ctx.used:
                continue
            pm = ctx.party_match(l, e)
            if pm:
                _group(ctx, 1, "S1_COMPOSITE_EXACT", 95, {"criteria": {"amount_minor": l.amount_minor,
                                                                      "date": str(ctx.ldate(l)), "party_match": pm}}, [l], [e])
                break


def stage2(ctx, L, E):
    tol, win = ctx.cfg["amount_tolerance_minor"], ctx.cfg["date_window_days"]
    by_cur = defaultdict(list)
    for e in E:
        by_cur[e.currency].append(e)
    keys = {}
    for cur, lst in by_cur.items():
        lst.sort(key=lambda t: (t.amount_minor, t.id))
        keys[cur] = [t.amount_minor for t in lst]
    for l in L:
        if l.id in ctx.used or l.currency not in by_cur:
            continue
        lst, ks = by_cur[l.currency], keys[l.currency]
        lo, hi = bisect_left(ks, l.amount_minor - tol), bisect_right(ks, l.amount_minor + tol)
        c = [e for e in lst[lo:hi] if e.id not in ctx.used and ctx.days(l, e) <= win and not ctx.party_conflict(l, e)]
        if c:
            e = min(c, key=lambda x: (abs(x.amount_minor - l.amount_minor), ctx.days(l, x), x.id))
            dd, ad = ctx.days(l, e), abs(e.amount_minor - l.amount_minor)
            _group(ctx, 2, "S2_TOLERANCE", max(50, 90 - 5 * dd - (5 if ad else 0)),
                   {"criteria": {"date_diff_days": dd, "amount_diff_minor": ad, "tolerance_minor": tol,
                                 "window_days": win}}, [l], [e])


def _split_pass(ctx, targets, pool_all, target_is_ledger):
    tol, win = ctx.cfg["amount_tolerance_minor"], ctx.cfg["date_window_days"]
    max_legs, pool_n = ctx.cfg["split_max_legs"], ctx.cfg["split_pool_size"]
    for t in targets:
        if t.id in ctx.used or not (ctx.cp(t) or ctx.acct(t)):
            continue
        pool = [p for p in pool_all if p.id not in ctx.used and p.currency == t.currency
                and (p.amount_minor > 0) == (t.amount_minor > 0) and abs(p.amount_minor) < abs(t.amount_minor) + tol
                and ctx.days(t, p) <= win and ctx.party_match(t, p)]
        pool = sorted(pool, key=lambda p: (ctx.days(t, p), p.id))[:pool_n]
        found = None
        for size in range(2, max_legs + 1):
            for combo in itertools.combinations(pool, size):
                if abs(sum(p.amount_minor for p in combo) - t.amount_minor) <= tol:
                    found = combo
                    break
            if found:
                break
        if found:
            combo = sorted(found, key=lambda p: p.id)
            ev = {"criteria": {"target_id": t.id, "target_amount_minor": t.amount_minor, "legs": len(combo),
                               "party_match": ctx.party_match(t, combo[0]), "tolerance_minor": tol, "window_days": win}}
            if target_is_ledger:
                _group(ctx, 3, "S3_SPLIT_ONE_TO_MANY", 85, ev, [t], list(combo), match_type="one_to_many")
            else:
                _group(ctx, 3, "S3_SPLIT_MANY_TO_ONE", 85, ev, list(combo), [t], match_type="many_to_one")


def stage3(ctx, L, E):
    _split_pass(ctx, L, E, True)    # one ledger record settled by several statement lines
    _split_pass(ctx, E, L, False)   # one statement line (batch) covering several ledger records


def _tokens(s):
    return set(norm_text(s).split())


def _sim(a, b):
    if not a or not b:
        return 0
    ra = int(SequenceMatcher(None, a, b).ratio() * 100)
    ta, tb = set(a.split()), set(b.split())
    jac = int(100 * len(ta & tb) / len(ta | tb)) if ta | tb else 0
    return max(ra, jac)


def similarity(ctx, l, e):
    name = _sim(ctx.cp(l), ctx.cp(e))
    narr = _sim(norm_text(l.narration), norm_text(e.narration))
    rl, re_ = norm_ref(l.ext_ref), norm_ref(e.ext_ref)
    ref = int(SequenceMatcher(None, rl, re_).ratio() * 100) if rl and re_ else 0
    return {"name": name, "narration": narr, "reference": ref}


def stage4(ctx, L, E):
    tol, win, thr = ctx.cfg["amount_tolerance_minor"], ctx.cfg["fuzzy_window_days"], ctx.cfg["fuzzy_threshold"]
    idx = defaultdict(list)
    for e in E:
        idx[(e.currency, e.amount_minor)].append(e)
    cands = []
    for l in L:
        if l.id in ctx.used:
            continue
        pool = idx.get((l.currency, l.amount_minor), []) if tol == 0 else \
            [e for e in E if e.currency == l.currency and abs(e.amount_minor - l.amount_minor) <= tol]
        for e in pool:
            if e.id in ctx.used:
                continue
            dd = ctx.days(l, e)
            if dd > win:
                continue
            if "-".join(map(str, sorted((l.id, e.id)))) in ctx.rejected:
                continue
            comp = similarity(ctx, l, e)
            if comp["name"] < 40 and comp["narration"] < 40 and comp["reference"] >= 75:
                continue  # only the reference is close: left for a 'wrong_reference' exception, not proposed as a match
            score = int(max(comp.values()) * 0.8) + int(20 * (1 - dd / (win + 1)))
            if score >= thr:
                cands.append((-score, l.id, e.id, l, e, comp, dd))
    cands.sort(key=lambda c: c[:3])
    for ns, _, _, l, e, comp, dd in cands:
        if l.id in ctx.used or e.id in ctx.used:
            continue
        _group(ctx, 4, "S4_FUZZY", -ns, {"proposal_only": True, "similarity": comp, "date_diff_days": dd,
                                        "criteria": {"amount_minor": l.amount_minor, "threshold": thr}},
               [l], [e], status="proposed")


# ------------------------------------------------------------------ orchestration
def run_matching(org, actor_id=None, now=None):
    """Run all stages over currently unmatched transactions. Caller owns the transaction."""
    cfg = settings_for(org)
    run = ReconRun(org_id=org.id, triggered_by=actor_id, started_at=now or utcnow())
    db.session.add(run)
    db.session.flush()
    ctx = Ctx(org, cfg, run)
    ctx.aliases = {a.alias_norm: a.canonical_norm for a in db.session.execute(
        select(Alias).where(Alias.org_id == org.id, Alias.status == "active")).scalars()}
    for r in db.session.execute(select(RefRule).where(RefRule.org_id == org.id, RefRule.status == "active")).scalars():
        ctx.refmap[norm_ref(r.ref_b)] = norm_ref(r.ref_a)
    ctx.rejected = {k for (k,) in db.session.execute(select(MatchGroup.pair_key).where(
        MatchGroup.org_id == org.id, MatchGroup.status == "rejected")).all()}
    stype = {s.id: s.source_type for s in db.session.execute(select(Source).where(Source.org_id == org.id)).scalars()}
    txns = db.session.execute(select(Transaction).where(Transaction.org_id == org.id,
                                                        Transaction.reconciliation_status == "unmatched")
                              .order_by(Transaction.id)).scalars().all()
    L = [t for t in txns if stype.get(t.source_id) == "ledger"]
    E = [t for t in txns if stype.get(t.source_id) != "ledger"]
    for fn in (stage0, stage1, stage2, stage3, stage4):
        fn(ctx, [t for t in L if t.id not in ctx.used], [t for t in E if t.id not in ctx.used])
    stats = dict(ctx.stats)
    stats.update({"considered": len(txns), "ledger_considered": len(L), "external_considered": len(E),
                  "confirmed": sum(v for k, v in stats.items() if k.endswith("_confirmed")),
                  "proposed": sum(v for k, v in stats.items() if k.endswith("_proposed")),
                  "left_unmatched": sum(1 for t in txns if t.reconciliation_status == "unmatched")})
    run.finished_at, run.stats_json = utcnow(), stats
    audit.log(org.id, "recon.run", "recon_run", run.id, after=stats, actor_id=actor_id,
              actor_email="user:%s" % actor_id if actor_id else "system")
    return run, stats


def _release(group):
    for leg in group.legs:
        leg.active = False
        t = db.session.get(Transaction, leg.transaction_id)
        if t.reconciliation_status in ("matched", "proposed"):
            t.reconciliation_status = "unmatched"


def confirm_proposal(group, user):
    if group.status != "proposed":
        raise ApiError("invalid_state", "Only proposed matches can be confirmed", 409)
    group.status, group.decided_by = "confirmed", user.id
    for leg in group.legs:
        db.session.get(Transaction, leg.transaction_id).reconciliation_status = "matched"
    audit.log(group.org_id, "match.confirmed", "match_group", group.id, before={"status": "proposed"},
              after={"status": "confirmed", "pair_key": group.pair_key}, actor_id=user.id, actor_email=user.email)
    from . import learning, webhooks
    learning.suggest_from_group(group)
    webhooks.emit(group.org_id, "match.confirmed", {"match_group_id": group.id, "rule_id": group.rule_id})


def reject_proposal(group, user):
    if group.status != "proposed":
        raise ApiError("invalid_state", "Only proposed matches can be rejected", 409)
    group.status, group.decided_by = "rejected", user.id
    _release(group)
    audit.log(group.org_id, "match.rejected", "match_group", group.id, before={"status": "proposed"},
              after={"status": "rejected"}, actor_id=user.id, actor_email=user.email)


def invalidate_group(group, user, reason):
    if group.status != "confirmed":
        raise ApiError("invalid_state", "Only confirmed matches can be invalidated", 409)
    group.status, group.decided_by = "invalidated", user.id
    _release(group)
    audit.log(group.org_id, "match.invalidated", "match_group", group.id, before={"status": "confirmed"},
              after={"status": "invalidated", "reason": reason[:300]}, actor_id=user.id, actor_email=user.email)


def create_manual_group(org_id, txn_ids, actor_id, actor_email, note=""):
    """Used when an approved resolution links transactions manually."""
    txns = [db.session.get(Transaction, i) for i in txn_ids]
    if any(t is None or t.org_id != org_id for t in txns) or len(set(txn_ids)) != len(txn_ids) or len(txns) < 2:
        raise ApiError("validation_error", "Manual match needs 2+ distinct transactions of this organisation", 422)
    if any(t.reconciliation_status not in ("unmatched",) for t in txns):
        raise ApiError("conflict", "All transactions must be unmatched", 409)
    stype = {s.id: s.source_type for s in db.session.execute(select(Source).where(Source.org_id == org_id)).scalars()}
    L = [t for t in txns if stype.get(t.source_id) == "ledger"]
    E = [t for t in txns if stype.get(t.source_id) != "ledger"]

    class _C:  # minimal context for _group
        pass
    ctx = _C()
    ctx.org = type("O", (), {"id": org_id})()
    ctx.run, ctx.used, ctx.stats = None, set(), defaultdict(int)
    g = _group(ctx, 9, "MANUAL", 100, {"manual": True, "note": note[:300]}, L, E, match_type="manual")
    audit.log(org_id, "match.manual_created", "match_group", g.id, after={"transactions": sorted(txn_ids)},
              actor_id=actor_id, actor_email=actor_email)
    return g
