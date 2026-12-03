import io
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app import db
from app.models import ExceptionRecord, Notification, ReportSchedule
from app.services import notifications, reports
from tests.conftest import Api, sysdb
from tests.test_workflow import loaded, mk_sources, upload  # noqa: F401


class Sender:
    def __init__(self, fail_times=0, message="boom"):
        self.sent, self.fail_times, self.message = [], fail_times, message

    def __call__(self, to, subject, body):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise notifications.SendError(self.message)
        self.sent.append((to, subject, body))


def senders(s):
    return {"email": s, "whatsapp": s}


def _notifs(a):
    return a.get("/api/notifications?per_page=100").get_json()["items"]


# ------------------------------------------------------------------ F18
def test_settings_validation_and_permissions(app, org1, admin_api, role_api):
    assert admin_api.post("/api/notifications/settings", json={"channel": "email", "recipient": "nope"}).status_code == 422
    assert admin_api.post("/api/notifications/settings", json={"channel": "sms", "recipient": "x@y.z"}).status_code == 422
    assert admin_api.post("/api/notifications/settings", json={"channel": "email", "recipient": "a@b.co", "events": ["x"]}).status_code == 422
    assert admin_api.post("/api/notifications/settings", json={"channel": "email", "recipient": "a@b.co"}).status_code == 201
    assert admin_api.post("/api/notifications/settings", json={"channel": "email", "recipient": "a@b.co"}).status_code == 409
    off = role_api(org1["org_id"], "officer")
    assert off.post("/api/notifications/settings", json={"channel": "email", "recipient": "z@b.co"}).status_code == 403
    assert off.get("/api/notifications/settings").status_code == 200
    ch = admin_api.get("/api/notifications/channels").get_json()
    assert ch["email"]["configured"] is False and "password" not in str(ch).lower()


def test_sla_breach_alerts_once_and_delivery_status(app, org1, loaded):
    loaded.post("/api/reconciliation/run")
    loaded.post("/api/notifications/settings", json={"channel": "email", "recipient": "ops@example.com"})
    loaded.post("/api/notifications/settings", json={"channel": "whatsapp", "recipient": "254700000001"})
    future = datetime.now(timezone.utc) + timedelta(days=10)
    from app.models import Organisation

    def scan(now):
        with app.app_context():
            with db.tenant_context(org1["org_id"]):
                r = notifications.sla_scan(db.session.get(Organisation, org1["org_id"]), now)
                db.session.commit()
            db.session.remove()
            return r
    assert scan(future) == {"breached": 5, "notifications": 10}
    assert scan(future + timedelta(hours=1)) == {"breached": 0, "notifications": 0}  # no duplicate alerts
    s = Sender()
    with app.app_context():
        notifications.process_pending(future, senders(s))
    mine = _notifs(loaded)
    assert len(mine) == 10 and all(n["status"] == "sent" for n in mine)
    assert sum(1 for x in s.sent if x[1].startswith("SLA breach")) >= 10
    assert loaded.get("/api/exceptions?breached=1").status_code == 200


def test_retry_backoff_dead_letter_and_secret_redaction(app, org1, loaded):
    app.config["SMTP_PASSWORD"] = "s3cr3t-smtp-pass"
    try:
        with sysdb() as s:
            n = notifications.enqueue(org1["org_id"], "email", "x@example.com", "S", "B", "k1")
            nid = n.id
        bad = Sender(fail_times=99, message="auth failed for s3cr3t-smtp-pass")
        t0 = datetime.now(timezone.utc) + timedelta(seconds=1)
        times = []
        with app.app_context():
            for i in range(5):
                notifications.process_pending(t0 + timedelta(hours=3 * i), senders(bad))
        row = [x for x in _notifs(loaded) if x["id"] == nid][0]
        assert row["status"] == "dead" and row["attempts"] == 5
        assert "s3cr3t" not in row["last_error"] and "[REDACTED]" in row["last_error"]
        # manual retry (admin) with a working sender path: failing again keeps it visible, no crash
        r = loaded.post("/api/notifications/%d/retry" % nid)
        assert r.status_code in (200,) and r.get_json()["status"] in ("failed", "dead", "sent")
        assert loaded.post("/api/notifications/%d/retry" % nid).status_code in (200, 409)
    finally:
        app.config["SMTP_PASSWORD"] = ""


def test_dedupe_and_test_send_never_returns_secrets(app, org1, admin_api):
    with sysdb():
        a = notifications.enqueue(org1["org_id"], "email", "x@example.com", "S", "B", "same-key")
        b = notifications.enqueue(org1["org_id"], "email", "x@example.com", "S", "B", "same-key")
    assert a is not None and b is None
    r = admin_api.post("/api/notifications/test", json={"channel": "email", "recipient": "x@example.com"})
    assert r.status_code == 200 and r.get_json()["status"] in ("failed", "sent")  # SMTP unconfigured -> failed, reported
    assert "SMTP is not configured" in r.get_json()["last_error"]
    assert admin_api.post("/api/notifications/test", json={"channel": "whatsapp", "recipient": "254700000001"}).get_json()["status"] == "failed"


def test_notification_tenant_isolation(app, loaded, org2):
    loaded.post("/api/notifications/test", json={"channel": "email", "recipient": "x@example.com"})
    other = Api(app)
    other.login(org2["admin_email"])
    assert other.get("/api/notifications").get_json()["total"] == 0


# ------------------------------------------------------------------ F16
def test_report_preview_contents(loaded):
    loaded.post("/api/reconciliation/run")
    p = loaded.get("/api/reports/preview?type=daily_summary").get_json()
    assert "Match rate: 64.71% by count" in p["body"] and "Open exceptions: 5" in p["body"]
    assert "KES 2975.00" in p["body"]
    ag = loaded.get("/api/reports/preview?type=ageing").get_json()
    assert "0-1 days: 5 exceptions" in ag["body"]
    var = loaded.get("/api/reports/preview?type=variance").get_json()
    assert "amount_mismatch: 1 open, KES 50.00" in var["body"]
    assert loaded.get("/api/reports/preview?type=nope").status_code == 422


def test_schedule_runs_once_per_local_day_and_handles_timezone(app, org1, loaded):
    assert loaded.post("/api/reports/schedules", json={"report_type": "daily_summary", "channel": "email",
                                                       "recipients": ["boss@example.com", "cfo@example.com"], "hour_local": 7}).status_code == 201
    assert loaded.post("/api/reports/schedules", json={"report_type": "daily_summary", "channel": "email", "recipients": ["bad"]}).status_code == 422
    assert loaded.post("/api/reports/schedules", json={"report_type": "daily_summary", "channel": "email",
                                                       "recipients": ["a@b.co"], "hour_local": 25}).status_code == 422
    # Africa/Nairobi is UTC+3: 03:30Z = 06:30 local (not due), 04:30Z = 07:30 local (due)
    day = datetime(2031, 3, 10, tzinfo=timezone.utc)
    with app.app_context():
        assert reports.run_due(day.replace(hour=3, minute=30)) == 0
        assert reports.run_due(day.replace(hour=4, minute=30)) >= 1
        assert reports.run_due(day.replace(hour=9)) == 0  # same local date: no repeat
        assert reports.run_due(day.replace(hour=4, minute=30) + timedelta(days=1)) >= 1  # next local day
    runs = loaded.get("/api/reports/runs").get_json()["items"]
    mine = [r for r in runs if r["schedule_id"]]
    assert len(mine) == 2 and all(r["notifications_created"] == 2 for r in mine)
    # late-night UTC that is already "tomorrow" locally: 22:30Z on the 10th = 01:30 on the 11th (<7) -> not due
    with app.app_context():
        assert reports.run_due(day.replace(hour=22, minute=30)) == 0


def test_run_now_permissions_and_delivery_log(app, org1, loaded, role_api):
    body = {"report_type": "ageing", "channel": "email", "recipients": ["boss@example.com"]}
    assert role_api(org1["org_id"], "auditor").post("/api/reports/run", json=body).status_code == 403
    r = role_api(org1["org_id"], "officer").post("/api/reports/run", json=body)
    assert r.status_code == 201 and r.get_json()["queued"] == 1
    s = Sender()
    with app.app_context():
        notifications.process_pending(datetime.now(timezone.utc) + timedelta(minutes=1), senders(s))
    assert any("ageing report" in x[1] for x in s.sent)
    assert any(n["subject"].startswith("[") and n["status"] == "sent" for n in _notifs(loaded))
    # whatsapp recipients are validated as non-email
    assert loaded.post("/api/reports/run", json=dict(body, channel="whatsapp", recipients=["254700000001"])).status_code == 201


def test_schedule_management_is_admin_only(app, org1, admin_api, role_api):
    s = admin_api.post("/api/reports/schedules", json={"report_type": "variance", "channel": "email", "recipients": ["a@b.co"]}).get_json()
    off = role_api(org1["org_id"], "officer")
    assert off.patch("/api/reports/schedules/%d" % s["id"], json={"enabled": False}).status_code == 403
    assert admin_api.patch("/api/reports/schedules/%d" % s["id"], json={"enabled": False}).get_json()["enabled"] is False
    assert admin_api.delete("/api/reports/schedules/%d" % s["id"]).status_code == 200
    assert admin_api.patch("/api/reports/schedules/%d" % s["id"], json={"enabled": True}).status_code == 404


# ------------------------------------------------------------------ F17
CHECKOFF = ("employer_ref,employer_name,employee_ref,period,expected_amount\n"
            "emp-a,Alpha Schools,E1,2026-10,1000.00\nEMP-A,Alpha Schools,E2,2026-10,1500.00\n"
            "EMP-B,Beta Hospital,E1,2026-10,2000.00\nEMP-C,Gamma County,E1,2026-10,500.00\n")


def _upload_checkoff(a, content=CHECKOFF):
    return a.post("/api/checkoffs/expected", data={"file": (io.BytesIO(content.encode()), "c.csv")}, content_type="multipart/form-data")


def test_checkoff_variance_statuses_and_exceptions(admin_api):
    r = _upload_checkoff(admin_api)
    assert r.status_code == 201 and r.get_json()["accepted"] == 4
    assert _upload_checkoff(admin_api).get_json()["duplicates"] == 4  # re-upload creates nothing new
    assert admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "emp-a", "period": "2026-10", "amount_minor": 250000}).status_code == 201
    assert admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "EMP-B", "period": "2026-10", "amount_minor": 150000}).status_code == 201
    s = admin_api.get("/api/checkoffs/summary?period=2026-10").get_json()
    by = {x["employer_ref"]: x for x in s["items"]}
    assert by["EMP-A"]["status"] == "reconciled" and by["EMP-A"]["variance_minor"] == 0 and by["EMP-A"]["employees"] == 2
    assert by["EMP-B"]["status"] == "short" and by["EMP-B"]["variance_minor"] == -50000
    assert by["EMP-C"]["status"] == "unremitted" and by["EMP-C"]["received_minor"] == 0
    assert s["totals"] == {"expected_minor": 500000, "received_minor": 400000, "variance_minor": -100000}
    r = admin_api.post("/api/checkoffs/raise-exceptions")
    assert r.get_json()["created"] == 2
    assert admin_api.post("/api/checkoffs/raise-exceptions").get_json()["created"] == 0  # idempotent
    ex = [e for e in admin_api.get("/api/exceptions").get_json()["items"] if e["type"] == "unremitted_deduction"]
    assert sorted(e["amount_minor"] for e in ex) == [50000, 50000]
    assert {e["detail"]["status"] for e in ex} == {"short", "unremitted"}


def test_checkoff_over_remittance_and_validation(admin_api):
    _upload_checkoff(admin_api)
    admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "EMP-C", "period": "2026-10", "amount_minor": 70000})
    c = [x for x in admin_api.get("/api/checkoffs/summary").get_json()["items"] if x["employer_ref"] == "EMP-C"][0]
    assert c["status"] == "over" and c["variance_minor"] == 20000
    assert admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "EMP-C", "period": "2026-13", "amount_minor": 1}).status_code == 422
    assert admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "EMP-C", "period": "2026-10", "amount_minor": -5}).status_code == 422
    assert admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "EMP-C", "period": "2026-10"}).status_code == 422
    assert _upload_checkoff(admin_api, "a,b\n1,2\n").status_code == 422
    bad = _upload_checkoff(admin_api, "employer_ref,employee_ref,period,expected_amount\nX,E1,2026-1,5\nY,E2,2026-10,abc\nZ,E3,2026-10,10\n")
    assert bad.get_json()["accepted"] == 1 and bad.get_json()["rejected"] == 2


def test_checkoff_auto_link_transactions_once(admin_api):
    led, bank = mk_sources(admin_api)
    upload(admin_api, bank, "Reference,Date,Debit,Credit,Counterparty,Description,Account\n"
                            "BK1,2026-11-05,,2500.00,ALPHA SCHOOLS,Check-off EMP-A October,\n"
                            "BK2,2026-11-06,,99.00,OTHER,unrelated,\n")
    _upload_checkoff(admin_api)
    r = admin_api.post("/api/checkoffs/auto-link", json={"employer_ref": "EMP-A", "period": "2026-10"}).get_json()
    assert r["linked"] == 1 and r["items"][0]["received_minor"] == 250000
    assert admin_api.post("/api/checkoffs/auto-link", json={"employer_ref": "EMP-A", "period": "2026-10"}).get_json()["linked"] == 0
    a = [x for x in admin_api.get("/api/checkoffs/summary?period=2026-10").get_json()["items"] if x["employer_ref"] == "EMP-A"][0]
    assert a["status"] == "reconciled"
    tid = r["items"][0]["txn_id"]
    assert admin_api.post("/api/checkoffs/remittances", json={"employer_ref": "EMP-A", "period": "2026-10", "txn_id": tid}).status_code == 409


def test_checkoff_permissions_and_isolation(app, org1, org2, admin_api, role_api):
    _upload_checkoff(admin_api)
    assert _upload_checkoff(role_api(org1["org_id"], "auditor")).status_code == 403
    assert role_api(org1["org_id"], "auditor").get("/api/checkoffs/summary").status_code == 200
    other = Api(app)
    other.login(org2["admin_email"])
    assert other.get("/api/checkoffs/summary").get_json()["items"] == []
