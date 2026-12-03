"""Organisation settings and user administration (F8). Admin-only; tenant derived from the session."""
from zoneinfo import ZoneInfo

from flask import Blueprint, g, jsonify, request
from sqlalchemy import func, select, update

from .. import audit, db
from ..models import RefreshToken, ROLES, Transaction, User, utcnow
from ..security import (ApiError, actor, get_or_404, hash_password, json_body, require, require_fields,
                        validate_email, validate_password)
from ..serialize import ORG_F, USER_F, ser

bp = Blueprint("admin", __name__, url_prefix="/api")

MATCHING_KEYS = {"date_window_days": (0, 30), "timing_days": (0, 60), "amount_tolerance_minor": (0, 10_000_000),
                 "fuzzy_threshold": (30, 100), "fuzzy_window_days": (0, 60), "split_max_legs": (2, 8),
                 "split_pool_size": (2, 30)}


@bp.get("/org")
@require("org:read")
def get_org():
    return jsonify(ser(g.org, *ORG_F))


@bp.patch("/org")
@require("org:update")
def update_org():
    data = json_body()
    before = ser(g.org, "name", "timezone", "currency", "maker_checker_threshold_minor", "sla_hours", "settings")
    if "name" in data:
        if not str(data["name"]).strip() or len(str(data["name"])) > 200:
            raise ApiError("validation_error", "Invalid name", 422)
        g.org.name = str(data["name"]).strip()
    if "timezone" in data:
        try:
            ZoneInfo(str(data["timezone"]))
        except Exception:
            raise ApiError("validation_error", "Unknown timezone", 422)
        g.org.timezone = data["timezone"]
    if "currency" in data and data["currency"] != g.org.currency:
        cur = str(data["currency"]).upper()
        if len(cur) != 3 or not cur.isalpha():
            raise ApiError("validation_error", "Currency must be a 3-letter ISO code", 422)
        if db.session.execute(select(func.count()).select_from(Transaction).where(Transaction.org_id == g.org_id)).scalar():
            raise ApiError("conflict", "Currency cannot change after transactions exist", 409)
        g.org.currency = cur
    for f, lo, hi in (("maker_checker_threshold_minor", 0, 10**13), ("sla_hours", 1, 8760)):
        if f in data:
            try:
                v = int(data[f])
            except (TypeError, ValueError):
                raise ApiError("validation_error", "%s must be an integer" % f, 422)
            if not lo <= v <= hi:
                raise ApiError("validation_error", "%s out of range" % f, 422)
            setattr(g.org, f, v)
    if "matching" in data:
        m = data["matching"]
        if not isinstance(m, dict):
            raise ApiError("validation_error", "matching must be an object", 422)
        cur = dict(g.org.settings or {})
        mm = dict(cur.get("matching", {}))
        for k, v in m.items():
            if k not in MATCHING_KEYS:
                raise ApiError("validation_error", "Unknown matching setting %s" % k, 422)
            lo, hi = MATCHING_KEYS[k]
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ApiError("validation_error", "%s must be an integer in [%d,%d]" % (k, lo, hi), 422)
            mm[k] = v
        cur["matching"] = mm
        g.org.settings = cur
    after = ser(g.org, "name", "timezone", "currency", "maker_checker_threshold_minor", "sla_hours", "settings")
    audit.log(g.org_id, "org.updated", "organisation", g.org_id, before=before, after=after, **actor())
    return jsonify(ser(g.org, *ORG_F))


# ------------------------------------------------------------------ users
def _active_admins():
    return db.session.execute(select(func.count()).select_from(User).where(
        User.org_id == g.org_id, User.role == "admin", User.is_active.is_(True))).scalar()


@bp.get("/users")
@require("users:read")
def list_users():
    rows = db.session.execute(select(User).where(User.org_id == g.org_id).order_by(User.id)).scalars().all()
    return jsonify({"items": [ser(u, *USER_F) for u in rows]})


@bp.post("/users")
@require("users:write")
def create_user():
    data = json_body()
    require_fields(data, "email", "password", "role")
    email = validate_email(data["email"])
    validate_password(data["password"])
    if data["role"] not in ROLES:
        raise ApiError("validation_error", "role must be one of %s" % ", ".join(ROLES), 422)
    with db.system_context():  # email is globally unique; existence check must see all tenants
        exists = db.session.execute(select(func.count()).select_from(User).where(User.email == email)).scalar()
    if exists:
        raise ApiError("conflict", "Email already in use", 409)
    u = User(org_id=g.org_id, email=email, full_name=str(data.get("full_name", ""))[:200],
             password_hash=hash_password(data["password"]), role=data["role"])
    db.session.add(u)
    db.session.flush()
    audit.log(g.org_id, "user.created", "user", u.id, after=ser(u, "email", "role", "is_active"), **actor())
    return jsonify(ser(u, *USER_F)), 201


@bp.patch("/users/<int:uid>")
@require("users:write")
def update_user(uid):
    u = get_or_404(User, uid)
    data = json_body()
    before = ser(u, "role", "is_active", "full_name")
    new_role = data.get("role", u.role)
    new_active = data.get("is_active", u.is_active)
    if new_role not in ROLES:
        raise ApiError("validation_error", "Invalid role", 422)
    if not isinstance(new_active, bool):
        raise ApiError("validation_error", "is_active must be boolean", 422)
    if u.id == g.user.id and (new_role != u.role or new_active is False):
        raise ApiError("forbidden", "You cannot change your own role or deactivate yourself", 403)
    losing_admin = u.role == "admin" and u.is_active and (new_role != "admin" or not new_active)
    if losing_admin and _active_admins() <= 1:
        raise ApiError("conflict", "At least one active admin is required", 409)
    changed_access = (new_role != u.role) or (new_active != u.is_active)
    u.role, u.is_active = new_role, new_active
    if "full_name" in data:
        u.full_name = str(data["full_name"])[:200]
    if changed_access:
        u.token_version += 1  # revoke outstanding sessions
        db.session.execute(update(RefreshToken).where(RefreshToken.user_id == u.id,
                                                      RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow()))
    audit.log(g.org_id, "user.updated", "user", u.id, before=before, after=ser(u, "role", "is_active", "full_name"), **actor())
    return jsonify(ser(u, *USER_F))


@bp.post("/users/<int:uid>/reset-password")
@require("users:write")
def reset_password(uid):
    u = get_or_404(User, uid)
    data = json_body()
    require_fields(data, "new_password")
    validate_password(data["new_password"])
    u.password_hash = hash_password(data["new_password"])
    u.token_version += 1
    db.session.execute(update(RefreshToken).where(RefreshToken.user_id == u.id,
                                                  RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow()))
    audit.log(g.org_id, "user.password_reset", "user", u.id, **actor())
    return jsonify({"ok": True})
