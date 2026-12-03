"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { Alert, Badge, Button, Card, Confirm, ErrorBox, PageHeader, Spinner, useLoad, errMsg } from "@/components/ui";
import type { OnboardingStatus } from "@/types/api";

interface Sandbox { demo_org_id: number; login: { email: string; password: string }; notice: string }

export default function OnboardingPage() {
  const { can, session, logout } = useAuth();
  const st = useLoad(() => api.get<OnboardingStatus>("/onboarding/status"), []);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState("");
  const [sandbox, setSandbox] = useState<Sandbox | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const isDemo = session?.org.is_demo;

  async function go(name: string, fn: () => Promise<string>) {
    setBusy(name); setMsg(null);
    try { setMsg({ kind: "success", text: await fn() }); await st.reload(); } catch (e) { setMsg({ kind: "error", text: errMsg(e) }); } finally { setBusy(""); }
  }
  function sample() {
    void api.get<{ ledger_csv: string; mpesa_csv: string }>("/onboarding/sample-files").then((r) => {
      for (const [name, text] of [["sample_ledger.csv", r.ledger_csv], ["sample_mpesa.csv", r.mpesa_csv]] as const) {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
        a.download = name; a.click(); URL.revokeObjectURL(a.href);
      }
    }).catch((e) => setMsg({ kind: "error", text: errMsg(e) }));
  }

  return (
    <>
      <PageHeader title="Onboarding & demo" subtitle="Guided setup for a new organisation and an isolated demonstration sandbox" />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      {st.error && <ErrorBox error={st.error} onRetry={st.reload} />}
      {st.loading && !st.data ? <Spinner /> : st.data && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Setup checklist">
            <ol className="space-y-2">
              {st.data.steps.map((s, i) => (
                <li key={s.key} className="flex items-center justify-between gap-2 rounded border border-slate-100 p-2 text-sm">
                  <span><span className="mr-2 inline-block w-5 text-center">{s.done ? "✓" : i + 1}</span>{s.title}</span>
                  <span className="flex items-center gap-2">{s.done ? <Badge value="completed">done</Badge> : <Link href={s.href} className="text-brand-600 underline">Go</Link>}</span>
                </li>
              ))}
            </ol>
            {can("sources:write") && <div className="mt-3"><Button busy={busy === "src"} variant="secondary" onClick={() => go("src", async () => { const r = await api.post<{ created: unknown[] }>("/onboarding/sources/defaults"); return r.created.length ? `Created ${r.created.length} standard source(s): Core Ledger, Bank Statement, M-Pesa Statement.` : "Standard sources already exist."; })}>Create standard sources (ledger, bank, M-Pesa)</Button></div>}
          </Card>
          <Card title={isDemo ? "Demo sandbox (this workspace)" : "Try it with synthetic data"}>
            {isDemo ? (
              <>
                <Alert kind="warn">You are inside a demo sandbox. Resetting deletes only this sandbox’s synthetic data and reseeds it. Real organisations are never touched.</Alert>
                {can("demo:manage") && <div className="flex flex-wrap gap-2"><Button variant="danger" onClick={() => setConfirmReset(true)}>Reset & reseed demo data…</Button></div>}
              </>
            ) : (
              <>
                <p className="mb-3 text-sm text-slate-600">Sample import is disabled in real organisations so synthetic rows can never mix with your financial records. Create a separate sandbox organisation, or download sample files to try the normal upload flow in a test source.</p>
                <div className="flex flex-wrap gap-2">
                  {can("demo:manage") && <Button busy={busy === "sb"} onClick={() => go("sb", async () => { setSandbox(await api.post<Sandbox>("/demo/sandbox")); return "Demo sandbox created. Save the credentials below — they are shown once."; })}>Create demo sandbox</Button>}
                  <Button variant="secondary" onClick={sample}>Download sample CSV files</Button>
                </div>
              </>
            )}
            {sandbox && (
              <div className="mt-3 rounded border border-green-200 bg-green-50 p-3 text-sm">
                <p className="font-medium">Sandbox credentials (shown once)</p>
                <p>Email: <code className="select-all">{sandbox.login.email}</code></p><p>Password: <code className="select-all">{sandbox.login.password}</code></p>
                <p className="mt-2 text-xs text-slate-600">{sandbox.notice}</p>
                <Button className="mt-2" variant="secondary" onClick={() => void logout().then(() => (window.location.href = "/login"))}>Sign out and open the sandbox</Button>
              </div>
            )}
          </Card>
        </div>
      )}
      {confirmReset && <Confirm danger title="Reset demo data?" confirmLabel="Reset and reseed" onCancel={() => setConfirmReset(false)} message="All synthetic transactions, exceptions and reports in THIS demo sandbox will be deleted and regenerated. The audit log is retained." onConfirm={async () => { setConfirmReset(false); await go("reset", async () => { await api.post("/demo/reset", { confirm: true }); return "Demo data reset and reseeded."; }); }} />}
    </>
  );
}
