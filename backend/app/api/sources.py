"""Source configuration with column-mapping templates (F1)."""
from flask import Blueprint, g, jsonify

from .. import audit, db
from ..models import SOURCE_TYPES, Source
from ..security import ApiError, actor, get_or_404, json_body, require, require_fields
from ..serialize import SOURCE_F, ser
from ..services.ingestion import TEMPLATES, validate_mapping
from sqlalchemy import select

bp = Blueprint("sources", __name__, url_prefix="/api/sources")


@bp.get("/templates")
@require("sources:read")
def templates():
    return jsonify(TEMPLATES)


@bp.get("")
@require("sources:read")
def list_sources():
    rows = db.session.execute(select(Source).where(Source.org_id == g.org_id).order_by(Source.id)).scalars().all()
    return jsonify({"items": [ser(s, *SOURCE_F) for s in rows]})


@bp.post("")
@require("sources:write")
def create_source():
    data = json_body()
    require_fields(data, "name", "source_type")
    if data["source_type"] not in SOURCE_TYPES:
        raise ApiError("validation_error", "source_type must be one of %s" % ", ".join(SOURCE_TYPES), 422)
    name = str(data["name"]).strip()
    if not name or len(name) > 120:
        raise ApiError("validation_error", "name is required (max 120 chars)", 422)
    if db.session.execute(select(Source.id).where(Source.org_id == g.org_id, Source.name == name)).first():
        raise ApiError("conflict", "A source with this name already exists", 409)
    mapping = validate_mapping(data.get("mapping_json"), data["source_type"])
    cur = str(data.get("currency") or g.org.currency).upper()
    if len(cur) != 3 or not cur.isalpha():
        raise ApiError("validation_error", "currency must be a 3-letter ISO code", 422)
    s = Source(org_id=g.org_id, name=name, source_type=data["source_type"], mapping_json=mapping, currency=cur,
               is_demo=g.org.is_demo)
    db.session.add(s)
    db.session.flush()
    audit.log(g.org_id, "source.created", "source", s.id, after=ser(s, "name", "source_type", "currency"), **actor())
    return jsonify(ser(s, *SOURCE_F)), 201


@bp.patch("/<int:sid>")
@require("sources:write")
def update_source(sid):
    s = get_or_404(Source, sid)
    data = json_body()
    before = ser(s, "name", "mapping_json", "is_active")
    if "name" in data:
        name = str(data["name"]).strip()
        if not name or len(name) > 120:
            raise ApiError("validation_error", "invalid name", 422)
        s.name = name
    if "mapping_json" in data:
        s.mapping_json = validate_mapping(data["mapping_json"], s.source_type)
    if "is_active" in data:
        if not isinstance(data["is_active"], bool):
            raise ApiError("validation_error", "is_active must be boolean", 422)
        s.is_active = data["is_active"]
    audit.log(g.org_id, "source.updated", "source", s.id, before=before,
              after=ser(s, "name", "mapping_json", "is_active"), **actor())
    return jsonify(ser(s, *SOURCE_F))
