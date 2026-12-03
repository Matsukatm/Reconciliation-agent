"""Authentication, tenant context resolution, CSRF and the RBAC permission matrix."""
import hashlib
import hmac
import re
import secrets
import uuid
from datetime import timedelta
from functools import wraps

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import current_app, g, jsonify, request
from sqlalchemy import select

from . import db
from .models import Organisation, RefreshToken, User, utcnow

ph = PasswordHasher()  # Argon2id (library default type)
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


class ApiError(Exception):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def error_response(code, message, status, details=None):
    body = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return jsonify(body), status


def json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("invalid_json", "Request body must be a JSON object", 400)
    return data


def require_fields(data, *names):
    missing = [n for n in names if data.get(n) in (None, "")]
    if missing:
        raise ApiError("validation_error", "Missing required field(s): " + ", ".join(missing), 422, {"fields": missing})


# ---------------------------------------------------------------- passwords
def hash_password(pw):
    return ph.hash(pw)


def verify_password(h, pw):
    try:
        return ph.verify(h, pw)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_password(pw):
    if not isinstance(pw, str) or len(pw) < 10:
        raise ApiError("weak_password", "Password must be at least 10 characters", 422)
    if len(pw) > 200:
        raise ApiError("weak_password", "Password too long", 422)
    if not (re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)):
        raise ApiError("weak_password", "Password must contain letters and digits", 422)


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email(email):
    if not isinstance(email, str) or not EMAIL_RE.match(email.strip()) or len(email) > 255:
        raise ApiError("validation_error", "Invalid email address", 422)
    return email.strip().lower()


# ---------------------------------------------------------------- tokens
def _secret():
    return current_app.config["SECRET_KEY"]


def make_access_token(user):
    now = utcnow()
    payload = {"sub": str(user.id), "org": user.org_id, "role": user.role, "tv": user.token_version,
               "jti": uuid.uuid4().hex, "iat": int(now.timestamp()),
               "exp": int((now + timedelta(minutes=current_app.config["ACCESS_TTL_MIN"])).timestamp())}
    return jwt.encode(payload, _secret(), algorithm="HS256")


def decode_access_token(tok):
    try:
        return jwt.decode(tok, _secret(), algorithms=["HS256"], options={"require": ["exp", "sub", "org"]})
    except jwt.PyJWTError:
        raise ApiError("unauthorized", "Invalid or expired token", 401)


def issue_refresh_token(user, family=None):
    raw = secrets.token_urlsafe(48)
    db.session.add(RefreshToken(org_id=user.org_id, user_id=user.id, token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                family=family or str(uuid.uuid4()),
                                expires_at=utcnow() + timedelta(days=current_app.config["REFRESH_TTL_DAYS"])))
    return raw


def set_auth_cookies(resp, access, refresh):
    secure = current_app.config["COOKIE_SECURE"]
    csrf = secrets.token_urlsafe(32)
    ttl = current_app.config["ACCESS_TTL_MIN"] * 60
    resp.set_cookie("access_token", access, httponly=True, secure=secure, samesite="Lax", max_age=ttl, path="/")
    resp.set_cookie("refresh_token", refresh, httponly=True, secure=secure, samesite="Lax",
                    max_age=current_app.config["REFRESH_TTL_DAYS"] * 86400, path="/api/auth")
    resp.set_cookie("csrf_token", csrf, httponly=False, secure=secure, samesite="Lax",
                    max_age=current_app.config["REFRESH_TTL_DAYS"] * 86400, path="/")
    return csrf


def clear_auth_cookies(resp):
    for name, path in (("access_token", "/"), ("refresh_token", "/api/auth"), ("csrf_token", "/")):
        resp.delete_cookie(name, path=path)


def check_csrf():
    c, h = request.cookies.get("csrf_token", ""), request.headers.get("X-CSRF-Token", "")
    if not c or not h or not hmac.compare_digest(c, h):
        raise ApiError("csrf_failed", "CSRF token missing or invalid", 403)


# ---------------------------------------------------------------- RBAC
ALL = ("admin", "officer", "approver", "auditor")
PERMS = {
    "org:read": ALL, "org:update": ("admin",),
    "users:read": ("admin",), "users:write": ("admin",),
    "sources:read": ALL, "sources:write": ("admin", "officer"),
    "imports:read": ALL, "imports:write": ("admin", "officer"),
    "txn:read": ALL,
    "recon:run": ("admin", "officer"), "recon:read": ALL,
    "match:confirm": ("admin", "officer", "approver"), "match:invalidate": ("admin", "approver"),
    "exc:read": ALL, "exc:work": ("admin", "officer", "approver"), "exc:propose": ("admin", "officer"),
    "exc:approve": ("admin", "approver"), "exc:post": ("admin", "approver"),
    "audit:read": ("admin", "auditor"), "audit:export": ("admin", "auditor"),
    "dashboard:read": ALL,
    "ai:use": ("admin", "officer", "approver"),
    "rules:read": ALL, "rules:review": ("admin", "approver"),
    "daraja:admin": ("admin",),
    "reports:read": ALL, "reports:manage": ("admin",), "reports:run": ("admin", "approver", "officer"),
    "checkoff:read": ALL, "checkoff:write": ("admin", "officer"),
    "notif:read": ALL, "notif:manage": ("admin",), "notif:test": ("admin",),
    "apikeys:manage": ("admin",), "webhooks:manage": ("admin",),
    "demo:manage": ("admin",),
}


def authenticate():
    """Resolve the caller from Bearer JWT or HttpOnly cookie; bind tenant context for RLS."""
    hdr = request.headers.get("Authorization", "")
    from_cookie = False
    if hdr.lower().startswith("bearer ") and not hdr[7:].startswith("rak_"):
        token = hdr[7:].strip()
    else:
        token = request.cookies.get("access_token")
        from_cookie = True
    if not token:
        raise ApiError("unauthorized", "Authentication required", 401)
    payload = decode_access_token(token)
    if from_cookie and request.method in UNSAFE:
        check_csrf()
    with db.system_context():
        user = db.session.get(User, int(payload["sub"]))
    if (not user or not user.is_active or user.org_id != payload["org"] or user.token_version != payload["tv"]):
        raise ApiError("unauthorized", "Session is no longer valid", 401)
    db.set_context(org_id=user.org_id, system=False)
    org = db.session.get(Organisation, user.org_id)
    g.user, g.org, g.org_id = user, org, user.org_id
    return user


def auth_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        authenticate()
        return fn(*a, **kw)
    return wrapper


def require(perm):
    allowed = PERMS[perm]

    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            authenticate()
            if g.user.role not in allowed:
                raise ApiError("forbidden", "Your role (%s) may not perform this action" % g.user.role, 403)
            return fn(*a, **kw)
        wrapper._perm = perm
        return wrapper
    return deco


def actor():
    return {"actor_id": g.user.id, "actor_email": g.user.email}


def get_or_404(model, ident, org_id=None):
    """Tenant-scoped primary-key lookup (application filter in addition to RLS)."""
    obj = db.session.get(model, ident)
    if obj is None or getattr(obj, "org_id", org_id or g.org_id) != (org_id or g.org_id):
        raise ApiError("not_found", "%s not found" % model.__name__, 404)
    return obj


def paginate(query, default=50, maximum=200):
    try:
        page = max(1, int(request.args.get("page", 1)))
        per = min(maximum, max(1, int(request.args.get("per_page", default))))
    except ValueError:
        raise ApiError("validation_error", "page/per_page must be integers", 422)
    from sqlalchemy import func, select as sel
    total = db.session.execute(sel(func.count()).select_from(query.order_by(None).subquery())).scalar()
    rows = db.session.execute(query.limit(per).offset((page - 1) * per)).scalars().all()
    return rows, {"page": page, "per_page": per, "total": total}
