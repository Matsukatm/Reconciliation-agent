#!/usr/bin/env python3
"""End-to-end smoke test against a RUNNING stack (default: the Next.js proxy on :3000, so cookies/CSRF/rewrites are
exercised exactly as a browser would). Usage:  python scripts/e2e_smoke.py [BASE_URL]
Exits non-zero on the first failed check. Uses only synthetic data and creates its own throw-away organisations."""
import io
import sys
import uuid

import requests

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:3000").rstrip("/")
PW = "Passw0rd!long1"
results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name + (("  -> " + str(extra)) if not cond and extra else ""))
    if not cond:
        print("\nE2E FAILED at: " + name)
        sys.exit(1)


class Client:
    def __init__(self):
        self.s = requests.Session()

    def call(self, method, path, **kw):
        h = kw.pop("headers", {})
        if method != "GET":
            h["X-CSRF-Token"] = self.s.cookies.get("csrf_token", "")
        return self.s.request(method, BASE + "/api" + path, headers=h, timeout=60, **kw)

    def get(self, p, **kw): return self.call("GET", p, **kw)
    def post(self, p, json=None, **kw): return self.call("POST", p, json=json if json is not None else {}, **kw)
    def patch(self, p, json=None, **kw): return self.call("PATCH", p, json=json, **kw)


def upload(c, sid, text, name):
    return c.post("/imports", data={"source_id": str(sid)}, files={"file": (name, io.BytesIO(text.encode()), "text/csv")}, json=None)


def snapshot(c):
    """Side-effect-free snapshot (note: /audit/verify itself appends an audit entry, so it is not used here)."""
    last = c.get("/audit?per_page=1").json()
    return (c.get("/transactions").json()["total"], c.get("/exceptions").json()["total"], last["total"], last["items"][0]["hash"])


def main():
    tag = uuid.uuid4().hex[:8]
    r = requests.get(BASE + "/api/health", timeout=30)
    check("health endpoint reachable through proxy", r.status_code == 200 and r.json()["database"] == "ok", r.text)

    admin_email = "e2e-admin-%s@example.com" % tag
    a = Client()
    r = a.post("/onboarding/signup", {"org_name": "E2E Org " + tag, "email": admin_email, "password": PW, "currency": "KES"})
    check("self-service signup", r.status_code == 201, r.text)
    r = a.post("/auth/login", {"email": admin_email, "password": PW})
    check("login sets session + csrf cookies", r.status_code == 200 and a.s.cookies.get("csrf_token") and a.s.cookies.get("access_token"), r.text)
    check("unsafe request without CSRF header is rejected",
          requests.post(BASE + "/api/sources", json={}, cookies=a.s.cookies, timeout=30).status_code == 403)

    srcs = {s["source_type"]: s["id"] for s in a.post("/onboarding/sources/defaults").json()["created"]}
    check("standard sources created", set(srcs) == {"ledger", "bank", "mpesa"})
    sample = a.get("/onboarding/sample-files").json()
    r1 = upload(a, srcs["ledger"], sample["ledger_csv"], "ledger.csv")
    r2 = upload(a, srcs["mpesa"], sample["mpesa_csv"], "mpesa.csv")
    check("import ledger + M-Pesa files", r1.status_code == 201 and r2.status_code == 201 and r1.json()["rejected"] == 0, (r1.text, r2.text))
    check("re-import of same file is idempotent", upload(a, srcs["mpesa"], sample["mpesa_csv"], "again.csv").json()["duplicate_file"] is True)
    n = a.get("/transactions").json()["total"]
    check("transactions persisted", n > 80, n)

    r = a.post("/reconciliation/run")
    st = r.json()["stats"]
    check("reconciliation run", r.status_code == 201 and st["confirmed"] > 25 and st["stage3_confirmed"] >= 1, st)
    check("second run creates nothing new", a.post("/reconciliation/run").json()["stats"]["confirmed"] == 0)
    dash = a.get("/dashboard").json()
    check("dashboard has data", dash["totals"]["match_rate_count"] > 50 and dash["exceptions"]["open"] > 5, dash["totals"])

    # maker-checker
    approver = "e2e-approver-%s@example.com" % tag
    check("create approver", a.post("/users", {"email": approver, "password": PW, "role": "approver"}).status_code == 201)
    a.patch("/org", {"maker_checker_threshold_minor": 1000})
    exc = [e for e in a.get("/exceptions?per_page=200").json()["items"] if e["type"] == "amount_mismatch"][0]
    r = a.post("/exceptions/%d/propose" % exc["id"], {"action": "adjustment", "note": "e2e adjustment"})
    check("propose adjustment (admin as maker)", r.status_code == 200 and r.json()["status"] == "proposed", r.text)
    appr_id = [x for x in a.get("/approvals?status=pending").json()["items"] if x["exception_id"] == exc["id"]][0]["id"]
    r = a.post("/approvals/%d/approve" % appr_id)
    check("maker cannot self-approve above threshold", r.status_code == 403 and r.json()["error"]["code"] == "maker_checker_violation", r.text)
    b = Client()
    b.post("/auth/login", {"email": approver, "password": PW})
    check("distinct approver approves", b.post("/approvals/%d/approve" % appr_id).status_code == 200)
    p1, p2 = b.post("/exceptions/%d/post" % exc["id"]), b.post("/exceptions/%d/post" % exc["id"])
    check("post once, repeat is idempotent", p1.status_code == 201 and p2.status_code == 200 and p2.json()["idempotent"], (p1.text, p2.text))
    check("close exception", b.post("/exceptions/%d/close" % exc["id"]).status_code == 200)

    r = a.get("/audit/verify")
    check("audit chain verifies", r.status_code == 200 and r.json()["ok"] and r.json()["checked"] > 10, r.text)
    pdf = a.get("/audit/export?format=pdf")
    check("audit PDF export", pdf.status_code == 200 and pdf.content[:4] == b"%PDF" and pdf.headers.get("X-Chain-Verified") == "true")
    ev = a.get("/exceptions/%d/evidence?format=csv" % exc["id"])
    check("exception evidence CSV export", ev.status_code == 200 and b"posting" in ev.content)

    aud = "e2e-auditor-%s@example.com" % tag
    a.post("/users", {"email": aud, "password": PW, "role": "auditor"})
    c = Client()
    c.post("/auth/login", {"email": aud, "password": PW})
    other = [e for e in a.get("/exceptions?status=open&per_page=5").json()["items"]][0]
    check("auditor is read-only (RBAC)", c.post("/exceptions/%d/comments" % other["id"], {"body": "x"}).status_code == 403
          and c.get("/audit").status_code == 200 and c.get("/users").status_code == 403)

    k = a.post("/api-keys", {"name": "e2e", "scopes": ["transactions:read"]}).json()
    pub = requests.get(BASE + "/api/v1/transactions?per_page=3", headers={"Authorization": "Bearer " + k["key"]}, timeout=30)
    check("public API with scoped key", pub.status_code == 200 and len(pub.json()["data"]) == 3)
    check("public API enforces scope", requests.get(BASE + "/api/v1/exceptions", headers={"Authorization": "Bearer " + k["key"]}, timeout=30).status_code == 403)
    a.post("/api-keys/%d/revoke" % k["id"])
    check("revoked key rejected", requests.get(BASE + "/api/v1/transactions", headers={"Authorization": "Bearer " + k["key"]}, timeout=30).status_code == 401)

    # demo sandbox isolation
    sb = a.post("/demo/sandbox")
    check("create demo sandbox", sb.status_code == 201, sb.text)
    before = snapshot(a)
    d = Client()
    d.post("/auth/login", sb.json()["login"])
    check("sandbox is flagged demo", d.get("/org").json()["is_demo"] is True)
    check("sandbox reset requires confirmation", d.post("/demo/reset", {}).status_code == 422)
    check("sandbox reset + reseed", d.post("/demo/reset", {"confirm": True}).status_code == 200)
    after = snapshot(a)
    check("REAL org data and audit head unchanged by demo reset", before == after, (before, after))
    check("real org cannot be reset", a.post("/demo/reset", {"confirm": True}).status_code == 403)
    check("sample import refused in real org", a.post("/onboarding/sample-import").status_code == 403)

    print("\nE2E OK: %d checks passed" % len(results))


if __name__ == "__main__":
    main()
