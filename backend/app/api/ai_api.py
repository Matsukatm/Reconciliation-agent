"""AI exception assistant endpoints (F13). Advisory output only."""
from flask import Blueprint, current_app, g, jsonify

from .. import ratelimit
from ..models import ExceptionRecord
from ..security import ApiError, get_or_404, require
from ..services import ai
from .exceptions import exc_dict

bp = Blueprint("ai_api", __name__, url_prefix="/api")


@bp.post("/exceptions/<int:eid>/ai-investigate")
@require("ai:use")
def investigate(eid):
    cfg = current_app.config
    ok, _ = ratelimit.hit("ai:%d" % g.user.id, 20, 60, cfg["REDIS_URL"], cfg["RATELIMIT_ENABLED"])
    if not ok:
        raise ApiError("rate_limited", "Too many AI requests; wait a minute", 429)
    e = get_or_404(ExceptionRecord, eid)
    out = ai.investigate(e, g.org)
    return jsonify({"ai": out, "exception": exc_dict(e)})


@bp.get("/ai/status")
@require("ai:use")
def status():
    cfg = current_app.config
    return jsonify({"enabled": bool(cfg["AI_ENABLED"] and cfg["OPENAI_API_KEY"]), "model": cfg["OPENAI_MODEL"],
                    "spent_today_micro_usd": ai.spent_today_micro(g.org_id),
                    "daily_cap_micro_usd": cfg["AI_DAILY_CAP_MICRO_USD"],
                    "mode_when_unavailable": "rules_only"})
