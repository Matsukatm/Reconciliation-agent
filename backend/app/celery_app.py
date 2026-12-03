"""Celery application: async delivery, retries and periodic jobs (Celery Beat).

Every task runs inside a Flask app context, uses explicit tenant context per organisation (see services), and releases
its DB session on exit. Beat polls the notification / webhook queues, so a worker outage only delays delivery - no
message is lost because state lives in PostgreSQL (retry/backoff/dedupe columns).
"""
from celery import Celery

from . import create_app, db
from .config import Config

celery = Celery("recon", broker=Config.CELERY_BROKER_URL, backend=None)
celery.conf.update(
    task_always_eager=Config.CELERY_EAGER, task_acks_late=True, worker_prefetch_multiplier=1, timezone="UTC",
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "deliver-notifications": {"task": "recon.deliver_notifications", "schedule": 30.0},
        "deliver-webhooks": {"task": "recon.deliver_webhooks", "schedule": 30.0},
        "run-due-reports": {"task": "recon.run_due_reports", "schedule": 300.0},
        "sla-scan": {"task": "recon.sla_scan", "schedule": 900.0},
    })
_app = None


def flask_app():
    global _app
    if _app is None:
        _app = create_app()
    return _app


def _run(fn):
    app = flask_app()
    with app.app_context():
        try:
            return fn()
        finally:
            db.session.remove()


@celery.task(name="recon.deliver_notifications", autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def deliver_notifications():
    from .services import notifications
    return _run(notifications.process_pending)


@celery.task(name="recon.deliver_webhooks", autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def deliver_webhooks():
    from .services import webhooks
    return _run(webhooks.process_due)


@celery.task(name="recon.run_due_reports", autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def run_due_reports():
    from .services import reports
    return _run(reports.run_due)


@celery.task(name="recon.sla_scan", autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def sla_scan():
    from .services import notifications
    return _run(notifications.sla_scan_all)
