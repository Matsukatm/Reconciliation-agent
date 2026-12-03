"""Self-service onboarding and the synthetic demo sandbox (F20)."""
import secrets

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import func, select

from .. import audit, db, ratelimit
from ..models import ExceptionRecord, ImportBatch, Organisation, ReconRun, Source, User
from ..security import ApiError, actor, json_body, require, require_fields
from ..serialize import ORG_F, SOURCE_F, ser
from ..services import demo, ingestion, tenants

bp = Blueprint("onboarding", __name__, url_prefix="/api")


@bp.post("/onboarding/signup")
def signup():
    """Public self-service organisation creation (can be disabled with ALLOW_SELF_SIGNUP=false)."""
    cfg = current_app.config
    if not cfg["ALLOW_SELF_SIGNUP"]:
        raise ApiError("forbidden", "Self-service signup is disabled", 403)
    ok, _ = ratelimit.hit("signup:%s" % request.remote_addr, 5, 3600, cfg["REDIS_URL"], cfg["RATELIMIT_ENABLED"])
    if not ok:
        raise ApiError("rate_limited", "Too many signups from this address", 429)
    d = json_body()
    require_fields(d, "org_name", "email", "password")
    want_demo = bool(d.get("demo", False))
    org, user = tenants.create_organisation(d["org_name"], d.get("currency", "KES"), d["email"], d["password"],
                                            full_name=str(d.get("full_name", "")), is_demo=want_demo,
                                            timezone=d.get("timezone", "Africa/Nairobi"))
    db.set_context(org_id=org.id)
    seeded = None
    if want_demo:
        seeded = demo.generate_synthetic_dataset(org.id, user.email, org.currency)
    return jsonify({"organisation": {"id": org.id, "name": org.name, "is_demo": org.is_demo}, "demo_seeded": seeded,
                    "message": "Organisation created. Sign in with the admin credentials you supplied."}), 201


@bp.get("/onboarding/status")
@require("org:read")
def status():
    oid = g.org_id
    n_src = db.session.execute(select(func.count()).select_from(Source).where(Source.org_id == oid)).scalar()
    n_imp = db.session.execute(select(func.count()).select_from(ImportBatch).where(ImportBatch.org_id == oid)).scalar()
    n_run = db.session.execute(select(func.count()).select_from(ReconRun).where(ReconRun.org_id == oid)).scalar()
    n_exc = db.session.execute(select(func.count()).select_from(ExceptionRecord).where(ExceptionRecord.org_id == oid)).scalar()
    n_usr = db.session.execute(select(func.count()).select_from(User).where(User.org_id == oid)).scalar()
    steps = [{"key": "organisation", "title": "Organisation profile", "done": True, "href": "/admin"},
             {"key": "team", "title": "Add team members (officer, approver, auditor)", "done": n_usr > 1, "href": "/admin"},
             {"key": "sources", "title": "Configure sources (ledger, bank, M-Pesa)", "done": n_src > 0, "href": "/onboarding"},
             {"key": "import", "title": "Import a statement and a ledger file", "done": n_imp > 0, "href": "/imports"},
             {"key": "reconcile", "title": "Run your first reconciliation", "done": n_run > 0, "href": "/results"},
             {"key": "exceptions", "title": "Review exceptions", "done": n_exc > 0, "href": "/exceptions"}]
    nxt = next((s["key"] for s in steps if not s["done"]), None)
    return jsonify({"is_demo": g.org.is_demo, "steps": steps, "next": nxt, "organisation": ser(g.org, *ORG_F)})


@bp.post("/onboarding/sources/defaults")
@require("sources:write")
def default_sources():
    """Create the standard ledger / bank / M-Pesa sources from the built-in mapping templates (idempotent by name)."""
    made = []
    for name, typ in (("Core Ledger", "ledger"), ("Bank Statement", "bank"), ("M-Pesa Statement", "mpesa")):
        if db.session.execute(select(Source.id).where(Source.org_id == g.org_id, Source.name == name)).first():
            continue
        s = Source(org_id=g.org_id, name=name, source_type=typ, mapping_json=ingestion.validate_mapping(None, typ),
                   currency=g.org.currency, is_demo=g.org.is_demo)
        db.session.add(s)
        db.session.flush()
        audit.log(g.org_id, "source.created", "source", s.id, after={"name": name, "source_type": typ}, **actor())
        made.append(s)
    return jsonify({"created": [ser(s, *SOURCE_F) for s in made]}), 201


@bp.get("/onboarding/sample-files")
@require("org:read")
def sample_files():
    """Downloadable synthetic sample CSVs (for real organisations to try the normal upload flow in a test source)."""
    from datetime import date
    led, mp, plan = demo.build_dataset(date.today())
    return jsonify({"ledger_csv": led, "mpesa_csv": mp, "note": "Synthetic data. Create a separate test source before importing."})


@bp.post("/onboarding/sample-import")
@require("demo:manage")
def sample_import():
    """Sample import is ONLY allowed in a demo organisation - never into real financial records."""
    if not g.org.is_demo:
        raise ApiError("forbidden", "Sample import is only available in a demo sandbox. Create one from the Onboarding page.", 403)
    return jsonify(demo.generate_synthetic_dataset(g.org_id, g.user.email, g.org.currency)), 201


@bp.post("/demo/sandbox")
@require("demo:manage")
def create_sandbox():
    """Create (once per real organisation) an isolated demo organisation seeded with synthetic data.
    Credentials of the sandbox's demo admin are returned once."""
    if g.org.is_demo:
        raise ApiError("conflict", "You are already in a demo sandbox", 409)
    parent = g.org_id
    with db.system_context():
        exists = db.session.execute(select(Organisation.id).where(Organisation.parent_org_id == parent,
                                                                   Organisation.is_demo.is_(True))).first()
    if exists:
        raise ApiError("conflict", "A demo sandbox already exists for this organisation. Sign in to it with the credentials "
                                   "shown at creation, or ask an admin to reset the password.", 409)
    pw = secrets.token_urlsafe(14) + "9a"
    email = "demo-%s@demo.invalid" % secrets.token_hex(4)
    org, user = tenants.create_organisation("%s (Demo Sandbox)" % g.org.name, g.org.currency, email, pw, is_demo=True,
                                            parent_org_id=parent, timezone=g.org.timezone, full_name="Demo Admin")
    db.set_context(org_id=org.id)
    seeded = demo.generate_synthetic_dataset(org.id, email, org.currency)
    db.set_context(org_id=parent)  # audit the creation in the caller's own chain, referencing the sandbox id only
    audit.log(parent, "demo.sandbox_created", "organisation", org.id, after={"demo_org_id": org.id}, **actor())
    return jsonify({"demo_org_id": org.id, "login": {"email": email, "password": pw},
                    "notice": "Sign out and sign in with these credentials to use the sandbox. The password is shown once.",
                    "seeded": seeded}), 201


@bp.post("/demo/reset")
@require("demo:manage")
def reset():
    """Reset + reseed the CURRENT organisation, which must be a demo organisation. Real organisations get 403."""
    if not g.org.is_demo:
        raise ApiError("forbidden", "Reset is only available in a demo sandbox", 403)
    body = request.get_json(silent=True) or {}
    if body.get("confirm") is not True:
        raise ApiError("confirmation_required", "Send {\"confirm\": true} to reset the demo data", 422)
    out = demo.reset_demo(g.org, g.user.id, g.user.email)
    return jsonify({"reset": True, "reseeded": out})
