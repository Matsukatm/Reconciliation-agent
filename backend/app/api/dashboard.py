"""Dashboard endpoint (F10)."""
from flask import Blueprint, g, jsonify, request

from ..security import ApiError, require
from ..services import dashboard

bp = Blueprint("dashboard", __name__, url_prefix="/api")


@bp.get("/dashboard")
@require("dashboard:read")
def get_dashboard():
    try:
        days = min(90, max(1, int(request.args.get("days", 14))))
    except ValueError:
        raise ApiError("validation_error", "days must be an integer", 422)
    return jsonify(dashboard.summary(g.org, days=days))
