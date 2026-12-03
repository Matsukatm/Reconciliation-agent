"""Reconciliation Agent v2 - Flask application factory."""
import importlib
import logging

from flask import Flask, jsonify, request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from . import db
from .config import Config
from .security import ApiError, error_response

BLUEPRINT_MODULES = ["auth", "admin", "sources", "imports", "reconciliation", "exceptions", "approvals", "audit_api",
                     "dashboard", "ai_api", "rules", "daraja_api", "reports_api", "checkoffs", "notifications_api",
                     "public_api", "integrations", "onboarding"]

log = logging.getLogger("recon")


class _Redact(logging.Filter):
    """Defence in depth: scrub obvious secrets from log records."""
    import re as _re
    _pat = _re.compile(r"(?i)(password|secret|token|api[_-]?key|authorization)(['\"]?\s*[:=]\s*['\"]?)([^\s,'\"}]+)")

    def filter(self, record):
        try:
            record.msg = self._pat.sub(r"\1\2[REDACTED]", str(record.getMessage()))
            record.args = ()
        except Exception:
            pass
        return True


def create_app(overrides=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)
    if not overrides or not overrides.get("TESTING"):
        Config.validate()
    app.config["MAX_CONTENT_LENGTH"] = (app.config["MAX_UPLOAD_MB"] + 1) * 1024 * 1024
    app.json.sort_keys = False
    logging.basicConfig(level=logging.INFO)
    logging.getLogger().addFilter(_Redact())
    for h in logging.getLogger().handlers:
        h.addFilter(_Redact())

    db.init_engine(app.config["DATABASE_URL"])

    # ------------------------------------------------------------ hooks
    @app.before_request
    def _preflight():
        if request.method == "OPTIONS":
            return "", 204

    @app.after_request
    def _finish(resp):
        # commit on success, roll back on any error status
        try:
            if db.session.registry.has():
                if resp.status_code < 400:
                    db.session.commit()
                else:
                    db.session.rollback()
        except IntegrityError as e:
            db.session.rollback()
            log.warning("integrity error on commit: %s", str(e.orig)[:200])
            resp = error_response("conflict", "Request conflicts with existing data", 409)[0]
            resp.status_code = 409
        origin = request.headers.get("Origin")
        if origin and origin in app.config["ALLOWED_ORIGINS"]:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-CSRF-Token, Authorization, X-API-Key, Idempotency-Key"
            resp.headers["Access-Control-Allow-Methods"] = "GET,POST,PUT,PATCH,DELETE,OPTIONS"
            resp.headers["Vary"] = "Origin"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @app.teardown_request
    def _teardown(exc):
        db.session.remove()

    # ------------------------------------------------------------ errors
    @app.errorhandler(ApiError)
    def _api_error(e):
        return error_response(e.code, e.message, e.status, e.details)

    @app.errorhandler(IntegrityError)
    def _integrity(e):
        db.session.rollback()
        log.warning("integrity error: %s", str(e.orig)[:200])
        return error_response("conflict", "Request conflicts with existing data", 409)

    @app.errorhandler(HTTPException)
    def _http(e):
        return error_response(e.name.lower().replace(" ", "_"), e.description, e.code)

    @app.errorhandler(Exception)
    def _unhandled(e):
        db.session.rollback()
        log.exception("unhandled error")
        return error_response("internal_error", "An unexpected error occurred", 500)

    # ------------------------------------------------------------ health
    @app.get("/api/health")
    def health():
        try:
            with db.engine.connect() as c:
                c.execute(text("SELECT 1"))
            return jsonify({"status": "ok", "database": "ok"})
        except Exception:
            return jsonify({"status": "degraded", "database": "unavailable"}), 503

    for name in BLUEPRINT_MODULES:
        try:
            mod = importlib.import_module("app.api." + name)
        except ModuleNotFoundError as e:  # allow incremental development only for our own modules
            if e.name == "app.api." + name:
                log.warning("blueprint module %s not present", name)
                continue
            raise
        app.register_blueprint(mod.bp)
    return app
