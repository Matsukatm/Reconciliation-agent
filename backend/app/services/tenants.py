"""Organisation + first admin creation. Runs in system context (no tenant exists yet)."""
import re
import secrets

from sqlalchemy import select

from .. import audit, db
from ..models import Organisation, User
from ..security import ApiError, hash_password, validate_email, validate_password


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "org"
    return s


def create_organisation(name, currency, admin_email, admin_password, full_name="", is_demo=False,
                        parent_org_id=None, timezone="Africa/Nairobi", validate_pw=True):
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise ApiError("validation_error", "Organisation name is required (max 200 chars)", 422)
    currency = (currency or "KES").upper()
    if len(currency) != 3 or not currency.isalpha():
        raise ApiError("validation_error", "Currency must be a 3-letter ISO code", 422)
    email = validate_email(admin_email)
    if validate_pw:
        validate_password(admin_password)
    with db.system_context():
        if db.session.execute(select(User.id).where(User.email == email)).first():
            raise ApiError("conflict", "Email already in use", 409)
        slug = slugify(name)
        if db.session.execute(select(Organisation.id).where(Organisation.slug == slug)).first():
            slug = "%s-%s" % (slug, secrets.token_hex(3))
        org = Organisation(name=name, slug=slug, currency=currency, timezone=timezone, is_demo=is_demo,
                           parent_org_id=parent_org_id, settings={})
        db.session.add(org)
        db.session.flush()
        user = User(org_id=org.id, email=email, full_name=full_name[:200], password_hash=hash_password(admin_password),
                    role="admin")
        db.session.add(user)
        db.session.flush()
        audit.log(org.id, "org.created", "organisation", org.id,
                  after={"name": org.name, "currency": currency, "is_demo": is_demo}, actor_id=user.id,
                  actor_email=user.email)
    return org, user
