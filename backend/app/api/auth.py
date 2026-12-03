"""Authentication endpoints (F8): Argon2id login, JWT access + rotating refresh tokens, CSRF, throttling."""
import hashlib

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select, update

from .. import audit, db, ratelimit
from ..models import RefreshToken, User, Organisation, utcnow
from ..security import (ApiError, PERMS, auth_required, check_csrf, clear_auth_cookies, hash_password, issue_refresh_token,
                        json_body, make_access_token, require_fields, set_auth_cookies, validate_email,
                        validate_password, verify_password)
from ..serialize import ORG_F, USER_F, ser

bp = Blueprint("auth", __name__, url_prefix="/api/auth")

_DUMMY_HASH = hash_password("dummy-password-for-timing-1")


def _client_ip():
    return request.remote_addr or "unknown"


def _session_payload(user, org):
    perms = sorted(p for p, roles in PERMS.items() if user.role in roles)
    return {"user": ser(user, *USER_F), "org": ser(org, *ORG_F), "permissions": perms}


def _throttle(key, limit, window=900):
    ok, _ = ratelimit.hit(key, limit, window, current_app.config["REDIS_URL"], current_app.config["RATELIMIT_ENABLED"])
    if not ok:
        raise ApiError("rate_limited", "Too many attempts. Try again later.", 429)


@bp.post("/login")
def login():
    data = json_body()
    require_fields(data, "email", "password")
    email = str(data["email"]).strip().lower()
    _throttle("login:%s:%s" % (_client_ip(), email), 10)
    _throttle("loginip:%s" % _client_ip(), 60)
    with db.system_context():
        user = db.session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    pw_ok = verify_password(user.password_hash if user else _DUMMY_HASH, str(data["password"]))
    if not user or not pw_ok or not user.is_active:
        raise ApiError("invalid_credentials", "Invalid email or password", 401)
    db.set_context(org_id=user.org_id)
    user.last_login_at = utcnow()
    org = db.session.get(Organisation, user.org_id)
    audit.log(user.org_id, "auth.login", "user", user.id, actor_id=user.id, actor_email=user.email)
    access = make_access_token(user)
    refresh = issue_refresh_token(user)
    ratelimit.clear_key("login:%s:%s" % (_client_ip(), email))
    resp = jsonify(_session_payload(user, org))
    set_auth_cookies(resp, access, refresh)
    return resp


@bp.post("/refresh")
def refresh():
    check_csrf()
    raw = request.cookies.get("refresh_token")
    if not raw:
        raise ApiError("unauthorized", "No refresh token", 401)
    h = hashlib.sha256(raw.encode()).hexdigest()
    with db.system_context():
        rt = db.session.execute(select(RefreshToken).where(RefreshToken.token_hash == h)).scalar_one_or_none()
        if rt is None:
            raise ApiError("unauthorized", "Invalid refresh token", 401)
        if rt.revoked_at is not None:
            # reuse of a rotated token => possible theft: revoke the whole family
            db.session.execute(update(RefreshToken).where(RefreshToken.family == rt.family,
                                                          RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow()))
            db.session.commit()
            raise ApiError("unauthorized", "Refresh token reuse detected; session revoked", 401)
        if rt.expires_at < utcnow():
            raise ApiError("unauthorized", "Refresh token expired", 401)
        user = db.session.get(User, rt.user_id)
        if not user or not user.is_active:
            raise ApiError("unauthorized", "Account disabled", 401)
        rt.revoked_at = utcnow()
        new_raw = issue_refresh_token(user, family=rt.family)
        org = db.session.get(Organisation, user.org_id)
    access = make_access_token(user)
    resp = jsonify(_session_payload(user, org))
    set_auth_cookies(resp, access, new_raw)
    return resp


@bp.post("/logout")
def logout():
    raw = request.cookies.get("refresh_token")
    if raw:
        h = hashlib.sha256(raw.encode()).hexdigest()
        with db.system_context():
            rt = db.session.execute(select(RefreshToken).where(RefreshToken.token_hash == h)).scalar_one_or_none()
            if rt:
                db.session.execute(update(RefreshToken).where(RefreshToken.family == rt.family,
                                                              RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow()))
    resp = jsonify({"ok": True})
    clear_auth_cookies(resp)
    return resp


@bp.get("/me")
@auth_required
def me():
    return jsonify(_session_payload(g.user, g.org))


@bp.post("/change-password")
@auth_required
def change_password():
    data = json_body()
    require_fields(data, "current_password", "new_password")
    if not verify_password(g.user.password_hash, str(data["current_password"])):
        raise ApiError("invalid_credentials", "Current password is incorrect", 403)
    validate_password(data["new_password"])
    g.user.password_hash = hash_password(data["new_password"])
    g.user.token_version += 1  # invalidates all outstanding access tokens
    db.session.execute(update(RefreshToken).where(RefreshToken.user_id == g.user.id,
                                                  RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow()))
    audit.log(g.org_id, "auth.password_changed", "user", g.user.id, actor_id=g.user.id, actor_email=g.user.email)
    access = make_access_token(g.user)
    refresh_raw = issue_refresh_token(g.user)
    resp = jsonify({"ok": True})
    set_auth_cookies(resp, access, refresh_raw)
    return resp
