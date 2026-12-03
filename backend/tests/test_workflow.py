import io

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select

from app import db
from app.models import Alias, ExceptionRecord, Posting, Transaction
from tests.conftest import Api, sysdb

LEDGER = """Reference,Date,Amount,Customer,Narration,Account
REF001,2026-11-01,1000.00,JOHN DOE,Rent,A1
REF002,2026-11-01,2500.00,JANE ROE,Fees,A2
REF003,2026-11-02,700.00,PETER PAN,Rates,A3
REF004,2026-11-03,300.00,MARY ANN,Misc,A4
,2026-11-03,500.00,ACME LTD,Invoice 9,A5
REF006,2026-11-04,1200.00,KILIMO SACCO,Batch,A6
REF007,2026-11-05,400.00,TOM JONES,Sub,A7
"""
BANK = """Reference,Date,Debit,Credit,Counterparty,Description,Account
REF001,2026-11-01,,1000.00,JOHN DOE,Deposit,
REF002,2026-11-01,,2500.00,JANE ROE,Deposit,
REF003,2026-11-02,,750.00,PETER PAN,Deposit,
BK55,2026-11-03,,500.00,ACME LTD,Transfer,
BKA,2026-11-04,,700.00,KILIMO SACCO,Part 1,
BKB,2026-11-04,,500.00,KILIMO SACCO,Part 2,
BK7,2026-11-07,,400.00,,Transfer,
BANKFEE,2026-11-05,25.00,,,Bank charges,
REV1,2026-11-06,100.00,,,Reversal of REF999,
REF002,2026-11-02,,2500.00,JANE ROE,Deposit again,
"""


def mk_sources(a):
    led = a.post("/api/sources", json={"name": "Core Ledger", "source_type": "ledger"}).get_json()["id"]
    bank = a.post("/api/sources", json={"name": "Equity Bank", "source_type": "bank"}).get_json()["id"]
    return led, bank


def upload(a, sid, content, name="f.csv"):
    data = content if isinstance(content, bytes) else content.encode()
    return a.post("/api/imports", data={"source_id": str(sid), "file": (io.BytesIO(data), name)},
                  content_type="multipart/form-data")


@pytest.fixture()
def loaded(admin_api):
    led, bank = mk_sources(admin_api)
    assert upload(admin_api, led, LEDGER).status_code == 201
    r = upload(admin_api, bank, BANK)
    assert r.status_code == 201
    admin_api.sources = (led, bank)
    return admin_api


# ------------------------------------------------------------------ F1-F3
def test_import_normalises_money_and_time(loaded):
    items = loaded.get("/api/transactions?per_page=200").get_json()["items"]
    assert len(items) == 17
    fee = [t for t in items if t["ext_ref"] == "BANKFEE"][0]
    assert fee["amount_minor"] == -2500 and fee["currency"] == "KES" and fee["kind"] == "fee"
    assert fee["occurred_at"].endswith("+00:00")  # tz-aware, stored in UTC
    # Nairobi midnight == 21:00 UTC previous day
    l1 = [t for t in items if t["ext_ref"] == "REF001" and t["source_id"] == loaded.sources[0]][0]
    assert l1["occurred_at"].startswith("2026-10-31T21:00:00")
    rev = [t for t in items if t["ext_ref"] == "REV1"][0]
    assert rev["kind"] == "reversal" and rev["amount_minor"] == -10000


def test_same_file_twice_creates_no_duplicates(loaded):
    led, bank = loaded.sources
    r = upload(loaded, bank, BANK, name="renamed.csv")
    assert r.status_code == 200 and r.get_json()["duplicate_file"] is True
    assert loaded.get("/api/transactions").get_json()["total"] == 17
    assert len(loaded.get("/api/imports").get_json()["items"]) == 2


def test_overlapping_statement_skips_duplicate_rows(loaded):
    led, bank = loaded.sources
    r = upload(loaded, bank, BANK + "NEWREF,2026-11-08,,10.00,X,New,\n").get_json()
    assert r["accepted"] == 1 and r["duplicates"] == 10 and r["rejected"] == 0
    assert loaded.get("/api/transactions").get_json()["total"] == 18


def test_identical_rows_in_one_file_are_kept_distinct(admin_api):
    led, bank = mk_sources(admin_api)
    r = upload(admin_api, bank, "Reference,Date,Debit,Credit,Counterparty,Description,Account\n"
                                "R1,2026-11-01,,5.00,A,x,\nR1,2026-11-01,,5.00,A,x,\n").get_json()
    assert r["accepted"] == 2


def test_row_errors_reported_and_retained(admin_api):
    led, bank = mk_sources(admin_api)
    bad = ("Reference,Date,Debit,Credit,Counterparty,Description,Account\n"
           "R1,2026-11-01,,10.00,A,ok,\nR2,not-a-date,,10.00,A,bad date,\nR3,2026-11-01,,abc,A,bad amount,\n"
           "R4,2026-11-01,,,A,no amount,\n")
    r = upload(admin_api, bank, bad)
    j = r.get_json()
    assert r.status_code == 201 and j["accepted"] == 1 and j["rejected"] == 3 and j["status"] == "completed_with_errors"
    assert {e["row"] for e in j["errors"]} == {3, 4, 5}
    rows = admin_api.get("/api/imports/%d/rows?errors_only=1" % j["batch_id"]).get_json()["items"]
    assert len(rows) == 3 and rows[0]["raw"]["Reference"] == "R2"


@pytest.mark.parametrize("payload,code", [(b"", 422), (b"Foo,Bar\n1,2\n", 422), (b"\x00\x01\x02binary", 422)])
def test_bad_files_rejected(admin_api, payload, code):
    led, bank = mk_sources(admin_api)
    assert upload(admin_api, bank, payload).status_code == code


def test_wrong_extension_and_missing_file(admin_api):
    led, bank = mk_sources(admin_api)
    assert upload(admin_api, bank, "a,b", name="x.exe").status_code == 415
    assert admin_api.post("/api/imports", data={"source_id": str(bank)}, content_type="multipart/form-data").status_code == 422
    assert upload(admin_api, 999999, "a,b").status_code == 404


def test_xlsx_import(admin_api):
    led, bank = mk_sources(admin_api)
    wb = Workbook()
    ws = wb.active
    ws.append(["Reference", "Date", "Amount", "Customer", "Narration", "Account"])
    ws.append(["X1", "2026-11-01", 1234.56, "ACME", "xlsx row", "A"])
    buf = io.BytesIO()
    wb.save(buf)
    r = upload(admin_api, led, buf.getvalue(), name="l.xlsx")
    assert r.status_code == 201 and r.get_json()["accepted"] == 1
    t = admin_api.get("/api/transactions").get_json()["items"][0]
    assert t["amount_minor"] == 123456


def test_officer_can_import_auditor_cannot(app, org1, admin_api, role_api):
    led, bank = mk_sources(admin_api)
    assert upload(role_api(org1["org_id"], "officer"), bank, BANK).status_code == 201
    assert upload(role_api(org1["org_id"], "auditor"), bank, BANK + "Z,2026-11-09,,1.00,,,\n").status_code == 403


# ------------------------------------------------------------------ F4/F5/F11
def test_reconciliation_stages_and_exception_taxonomy(loaded):
    r = loaded.post("/api/reconciliation/run")
    assert r.status_code == 201
    st = r.get_json()["stats"]
    assert st["stage0_confirmed"] == 2 and st["stage1_confirmed"] == 1 and st["stage2_confirmed"] == 1
    assert st["stage3_confirmed"] == 1 and st["confirmed"] == 5 and st["proposed"] == 0
    groups = loaded.get("/api/matches?per_page=50").get_json()["items"]
    split = [g for g in groups if g["stage"] == 3][0]
    assert split["match_type"] == "one_to_many" and split["evidence"]["ledger_sum"] == split["evidence"]["external_sum"] == 120000
    assert len(split["legs"]) == 3
    types = sorted(e["type"] for e in loaded.get("/api/exceptions?per_page=50").get_json()["items"])
    assert types == ["amount_mismatch", "duplicate", "fee_mismatch", "reversal", "unmatched"]
    am = [e for e in loaded.get("/api/exceptions").get_json()["items"] if e["type"] == "amount_mismatch"][0]
    assert am["detail"]["difference_minor"] == 5000


def test_rerun_is_idempotent(loaded):
    loaded.post("/api/reconciliation/run")
    n_groups = loaded.get("/api/matches").get_json()["total"]
    n_exc = loaded.get("/api/exceptions").get_json()["total"]
    st = loaded.post("/api/reconciliation/run").get_json()["stats"]
    assert st["confirmed"] == 0 and st["exceptions_created"] == 0
    assert loaded.get("/api/matches").get_json()["total"] == n_groups
    assert loaded.get("/api/exceptions").get_json()["total"] == n_exc


def test_transaction_cannot_be_in_two_active_matches(loaded, owner_engine):
    from sqlalchemy import text
    loaded.post("/api/reconciliation/run")
    with owner_engine.connect() as c:
        row = c.execute(text("SELECT transaction_id, group_id, org_id FROM match_legs WHERE active LIMIT 1")).one()
        with pytest.raises(Exception):
            c.execute(text("INSERT INTO match_legs (org_id, group_id, transaction_id, side, active) VALUES (:o,:g,:t,'ledger',true)"),
                      {"o": row[2], "g": row[1], "t": row[0]})
            c.commit()


def test_late_arriving_data_matches_and_autocloses_exception(loaded):
    led, bank = loaded.sources
    loaded.post("/api/reconciliation/run")
    upload(loaded, bank, "Reference,Date,Debit,Credit,Counterparty,Description,Account\nREF004,2026-11-03,,300.00,MARY ANN,Late,\n")
    st = loaded.post("/api/reconciliation/run").get_json()["stats"]
    assert st["stage0_confirmed"] == 1 and st["exceptions_auto_closed"] == 1


def test_timing_wrong_reference_exceptions(admin_api):
    led, bank = mk_sources(admin_api)
    upload(admin_api, led, "Reference,Date,Amount,Customer,Narration,Account\nTIM1,2026-11-01,100.00,A,x,\nINV12345,2026-11-01,200.00,B,rent march,\n")
    upload(admin_api, bank, "Reference,Date,Debit,Credit,Counterparty,Description,Account\nTIM1,2026-11-20,,100.00,A,x,\nINV12354,2026-11-01,,200.00,Z,qq,\n")
    st = admin_api.post("/api/reconciliation/run").get_json()["stats"]
    types = sorted(e["type"] for e in admin_api.get("/api/exceptions").get_json()["items"])
    assert "timing" in types and "wrong_reference" in types, (types, st)


def test_fuzzy_is_proposal_only_and_learning_needs_approval(admin_api, role_api, org1):
    led, bank = mk_sources(admin_api)
    upload(admin_api, led, "Reference,Date,Amount,Customer,Narration,Account\nL-77,2026-11-01,880.00,JOHN KAMAU MWANGI,School fees,\n")
    upload(admin_api, bank, "Reference,Date,Debit,Credit,Counterparty,Description,Account\nQX9,2026-11-05,,880.00,J KAMAU MWANGI,School fees term 3,\n")
    st = admin_api.post("/api/reconciliation/run").get_json()["stats"]
    assert st["stage4_proposed"] == 1 and st["confirmed"] == 0
    g = admin_api.get("/api/matches?status=proposed").get_json()["items"][0]
    assert g["evidence"]["proposal_only"] is True and g["evidence"]["similarity"]["name"] >= 60
    assert all(t["reconciliation_status"] == "proposed" for t in admin_api.get("/api/matches/%d" % g["id"]).get_json()["transactions"])
    # officer confirms -> match confirmed; alias is only SUGGESTED, has no effect yet
    off = role_api(org1["org_id"], "officer")
    assert off.post("/api/matches/%d/confirm" % g["id"]).status_code == 200
    assert off.post("/api/matches/%d/confirm" % g["id"]).status_code == 409
    sugg = admin_api.get("/api/rules/suggestions").get_json()
    assert sugg["aliases"] and sugg["aliases"][0]["status"] == "suggested"
    assert off.post("/api/rules/alias/%d/approve" % sugg["aliases"][0]["id"]).status_code == 403
    assert admin_api.post("/api/rules/alias/%d/approve" % sugg["aliases"][0]["id"]).status_code == 200
    assert admin_api.post("/api/rules/alias/%d/approve" % sugg["aliases"][0]["id"]).status_code == 409


def test_rejected_fuzzy_not_reproposed(admin_api):
    led, bank = mk_sources(admin_api)
    upload(admin_api, led, "Reference,Date,Amount,Customer,Narration,Account\nL-1,2026-11-01,880.00,JOHN KAMAU,School fees,\n")
    upload(admin_api, bank, "Reference,Date,Debit,Credit,Counterparty,Description,Account\nQ1,2026-11-06,,880.00,J KAMAU,School fees,\n")
    admin_api.post("/api/reconciliation/run")
    g = admin_api.get("/api/matches?status=proposed").get_json()["items"][0]
    assert admin_api.post("/api/matches/%d/reject" % g["id"]).status_code == 200
    st = admin_api.post("/api/reconciliation/run").get_json()["stats"]
    assert st.get("proposed", 0) == 0


def test_invalidate_match_releases_transactions(loaded):
    loaded.post("/api/reconciliation/run")
    g = [m for m in loaded.get("/api/matches?per_page=50").get_json()["items"] if m["stage"] == 0][0]
    assert loaded.post("/api/matches/%d/invalidate" % g["id"], json={}).status_code == 422
    assert loaded.post("/api/matches/%d/invalidate" % g["id"], json={"reason": "wrong customer"}).status_code == 200
    t = loaded.get("/api/matches/%d" % g["id"]).get_json()["transactions"]
    assert all(x["reconciliation_status"] == "unmatched" for x in t)


# ------------------------------------------------------------------ F6/F7
def _exc(a, typ):
    return [e for e in a.get("/api/exceptions?per_page=50").get_json()["items"] if e["type"] == typ][0]


def test_exception_lifecycle_and_maker_checker(app, org1, loaded, role_api):
    loaded.post("/api/reconciliation/run")
    loaded.patch("/api/org", json={"maker_checker_threshold_minor": 10000})
    approver = role_api(org1["org_id"], "approver")
    approver2 = role_api(org1["org_id"], "approver")
    officer = role_api(org1["org_id"], "officer")
    auditor = role_api(org1["org_id"], "auditor")
    e = _exc(loaded, "unmatched")  # 300.00 = 30000 minor >= 10000 threshold
    eid = e["id"]
    # permissions
    assert auditor.post("/api/exceptions/%d/comments" % eid, json={"body": "x"}).status_code == 403
    assert officer.post("/api/exceptions/%d/post" % eid).status_code == 403
    # invalid transitions
    assert loaded.post("/api/exceptions/%d/post" % eid).status_code == 409
    assert loaded.post("/api/exceptions/%d/propose" % eid, json={"action": "write_off"}).status_code == 422  # no note
    # assign + comment
    assert loaded.post("/api/exceptions/%d/assign" % eid, json={"assignee_id": officer.user["id"]}).get_json()["status"] == "assigned"
    assert loaded.post("/api/exceptions/%d/assign" % eid, json={"assignee_id": auditor.user["id"]}).status_code == 422
    assert officer.post("/api/exceptions/%d/comments" % eid, json={"body": "Called the customer"}).status_code == 201
    # the officer (maker) proposes a write-off above threshold
    r = officer.post("/api/exceptions/%d/propose" % eid, json={"action": "write_off", "note": "Uncollectable"})
    assert r.status_code == 200 and r.get_json()["status"] == "proposed"
    assert officer.post("/api/exceptions/%d/propose" % eid, json={"action": "write_off", "note": "again"}).status_code == 409
    appr = loaded.get("/api/approvals?status=pending").get_json()["items"]
    aid = [a for a in appr if a["exception_id"] == eid][0]["id"]
    assert [a for a in appr if a["id"] == aid][0]["requires_checker"] is True
    assert officer.post("/api/approvals/%d/approve" % aid).status_code == 403  # role
    # maker who is also an approver/admin cannot self-approve: make admin the maker on another exception
    e2 = _exc(loaded, "duplicate")  # 2500.00 -> above threshold
    assert loaded.post("/api/exceptions/%d/propose" % e2["id"], json={"action": "adjustment", "note": "dup credit"}).status_code == 200
    aid2 = [a for a in loaded.get("/api/approvals?status=pending").get_json()["items"] if a["exception_id"] == e2["id"]][0]["id"]
    r = loaded.post("/api/approvals/%d/approve" % aid2)
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "maker_checker_violation"
    assert approver.post("/api/approvals/%d/reject" % aid2, json={}).status_code == 422  # reason required
    assert approver.post("/api/approvals/%d/reject" % aid2, json={"note": "need evidence"}).status_code == 200
    assert loaded.get("/api/exceptions/%d" % e2["id"]).get_json()["status"] in ("open", "assigned")
    # distinct checker approves the first
    assert approver2.post("/api/approvals/%d/approve" % aid, json={"note": "ok"}).status_code == 200
    assert approver2.post("/api/approvals/%d/approve" % aid).status_code == 409  # already decided
    # post exactly once
    r1 = approver2.post("/api/exceptions/%d/post" % eid)
    r2 = approver2.post("/api/exceptions/%d/post" % eid)
    assert r1.status_code == 201 and r2.status_code == 200 and r2.get_json()["idempotent"] is True
    assert r1.get_json()["posting_id"] == r2.get_json()["posting_id"]
    with sysdb() as s:
        assert s.execute(select(func.count()).select_from(Posting).where(Posting.exception_id == eid)).scalar() == 1
    assert approver2.post("/api/exceptions/%d/close" % eid).status_code == 200
    assert approver2.post("/api/exceptions/%d/close" % eid).get_json()["idempotent"] is True
    d = loaded.get("/api/exceptions/%d" % eid).get_json()
    assert d["status"] == "closed" and d["posting"]["action"] == "write_off"
    assert [ev["event_type"] for ev in d["events"]][:2] == ["created", "assigned"]
    assert all(t["reconciliation_status"] == "resolved" for t in d["transactions"])


def test_below_threshold_may_be_approved_by_same_approver_user(app, org1, loaded, role_api):
    loaded.post("/api/reconciliation/run")
    e = _exc(loaded, "fee_mismatch")  # 25.00 < default threshold 1000.00
    assert loaded.post("/api/exceptions/%d/propose" % e["id"], json={"action": "write_off", "note": "bank fee"}).status_code == 200
    aid = loaded.get("/api/approvals?status=pending").get_json()["items"][0]["id"]
    assert loaded.post("/api/approvals/%d/approve" % aid).status_code == 200


def test_manual_match_resolution_links_transactions(loaded):
    loaded.post("/api/reconciliation/run")
    am = _exc(loaded, "amount_mismatch")
    ids = [am["txn_id"], am["related_txn_id"]]
    assert loaded.post("/api/exceptions/%d/propose" % am["id"], json={"action": "match_manual", "note": "customer short-paid",
                                                                       "txn_ids": [ids[0]]}).status_code == 422
    assert loaded.post("/api/exceptions/%d/propose" % am["id"], json={"action": "match_manual", "note": "short paid",
                                                                       "txn_ids": ids}).status_code == 200
    aid = loaded.get("/api/approvals?status=pending").get_json()["items"][0]["id"]
    assert loaded.post("/api/approvals/%d/approve" % aid).status_code == 200
    assert loaded.post("/api/exceptions/%d/post" % am["id"]).status_code == 201
    assert all(t["reconciliation_status"] == "matched" for t in loaded.get("/api/exceptions/%d" % am["id"]).get_json()["transactions"])


def test_attachment_upload_and_hash(loaded):
    loaded.post("/api/reconciliation/run")
    eid = _exc(loaded, "unmatched")["id"]
    r = loaded.post("/api/exceptions/%d/attachments" % eid, data={"file": (io.BytesIO(b"proof"), "p.txt")},
                    content_type="multipart/form-data")
    assert r.status_code == 201 and len(r.get_json()["sha256"]) == 64
    assert loaded.post("/api/exceptions/%d/attachments" % eid, data={"file": (io.BytesIO(b"MZ"), "x.exe")},
                       content_type="multipart/form-data").status_code == 415
    aid = r.get_json()["id"]
    d = loaded.get("/api/exceptions/%d/attachments/%d" % (eid, aid))
    assert d.status_code == 200 and d.data == b"proof"


# ------------------------------------------------------------------ F9/F10
def test_dashboard_arithmetic_matches_fixture(loaded):
    loaded.post("/api/reconciliation/run")
    d = loaded.get("/api/dashboard").get_json()
    t = d["totals"]
    assert (t["transactions"], t["matched"], t["unmatched"]) == (17, 11, 6)
    assert t["match_rate_count"] == round(100 * 11 / 17, 2)
    ex = d["exceptions"]
    assert ex["open"] == 5 and ex["value_at_risk_minor"] == 5000 + 30000 + 2500 + 10000 + 250000
    assert ex["by_type"]["duplicate"] == {"count": 1, "value_minor": 250000}
    assert ex["by_age"]["0-1"]["count"] == 5 and sum(b["count"] for b in ex["by_age"].values()) == 5
    assert len(d["trend"]) == 14 and sum(x["imported"] for x in d["trend"]) == 17
    assert sum(x["exceptions_raised"] for x in d["trend"]) == 5


def test_audit_export_formula_injection_and_pdf(app, org1, loaded, role_api):
    loaded.post("/api/reconciliation/run")
    eid = _exc(loaded, "unmatched")["id"]
    loaded.post("/api/exceptions/%d/comments" % eid, json={"body": "=HYPERLINK(\"http://evil\",\"x\")"})
    auditor = role_api(org1["org_id"], "auditor")
    r = auditor.get("/api/exceptions/%d/evidence?format=csv" % eid)
    assert r.status_code == 200 and "\n=HYPERLINK" not in r.get_data(as_text=True)
    from app.api.audit_api import make_csv
    out = make_csv(["h"], [["=1+1"], ["+cmd"], ["@SUM(A1)"], ["-2+3"], ["safe"], [42]]).decode("utf-8-sig")
    assert "'=1+1" in out and "'+cmd" in out and "'@SUM" in out and "'-2+3" in out and "\nsafe" in out and "\n42" in out
    pdf = auditor.get("/api/audit/export?format=pdf")
    assert pdf.status_code == 200 and pdf.data[:4] == b"%PDF" and pdf.headers["X-Chain-Verified"] == "true"
    csvr = auditor.get("/api/audit/export?format=csv")
    assert csvr.status_code == 200 and csvr.headers["X-Chain-Verified"] == "true"
    assert auditor.get("/api/audit/export?format=xml").status_code == 422
    assert role_api(org1["org_id"], "officer").get("/api/audit/export").status_code == 403
    assert auditor.get("/api/audit/verify").get_json()["ok"] is True
    items = auditor.get("/api/audit?action=exception.created&per_page=10").get_json()
    assert items["total"] == 5


def test_cross_tenant_isolation_of_business_data(app, loaded, org2):
    loaded.post("/api/reconciliation/run")
    eid = _exc(loaded, "unmatched")["id"]
    other = Api(app)
    other.login(org2["admin_email"])
    assert other.get("/api/exceptions").get_json()["total"] == 0
    assert other.get("/api/transactions").get_json()["total"] == 0
    assert other.get("/api/exceptions/%d" % eid).status_code == 404
    assert other.post("/api/exceptions/%d/comments" % eid, json={"body": "x"}).status_code == 404
    assert other.post("/api/exceptions/%d/propose" % eid, json={"action": "write_off", "note": "x"}).status_code == 404
    assert other.get("/api/exceptions/%d/evidence" % eid).status_code == 404
    assert other.get("/api/imports/1").status_code == 404
    assert other.get("/api/dashboard").get_json()["totals"]["transactions"] == 0
    # cannot import into someone else's source
    assert upload(other, loaded.sources[0], LEDGER).status_code == 404


def test_xlsx_decompression_bomb_rejected(admin_api):
    import zipfile
    led, bank = mk_sources(admin_api)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:  # ~200 MB of zeros compresses to ~200 KB
        z.writestr("xl/worksheets/sheet1.xml", b"0" * (200 * 1024 * 1024))
    assert len(buf.getvalue()) < 2 * 1024 * 1024
    r = upload(admin_api, bank, buf.getvalue(), name="bomb.xlsx")
    assert r.status_code == 413 and r.get_json()["error"]["code"] == "file_too_large"
    r = upload(admin_api, bank, b"PK\x03\x04 not really a zip", name="fake.xlsx")
    assert r.status_code == 422
