"use client";
import { FormEvent, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtMoney, parseMinor } from "@/lib/format";
import { Alert, Badge, Button, Card, ErrorBox, Field, Input, PageHeader, Spinner, Stat, Table, Td, useLoad, errMsg } from "@/components/ui";
import type { CheckOffRow } from "@/types/api";

export default function CheckoffsPage() {
  const { can } = useAuth();
  const [period, setPeriod] = useState("");
  const sum = useLoad(() => api.get<{ currency: string; items: CheckOffRow[]; totals: { expected_minor: number; received_minor: number; variance_minor: number } }>("/checkoffs/summary", { period }), [period]);
  const [msg, setMsg] = useState<{ kind: "success" | "error" | "info"; text: string } | null>(null);
  const [rem, setRem] = useState({ employer_ref: "", period: "", amount: "" });
  const fileRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState("");
  const cur = sum.data?.currency ?? "KES";

  async function run(name: string, fn: () => Promise<string>) {
    setBusy(name); setMsg(null);
    try { setMsg({ kind: "success", text: await fn() }); await sum.reload(); } catch (e) { setMsg({ kind: "error", text: errMsg(e) }); } finally { setBusy(""); }
  }
  function upload() {
    const f = fileRef.current?.files?.[0];
    if (!f) return;
    const fd = new FormData(); fd.append("file", f);
    void run("up", async () => { const r = await api.upload<{ accepted: number; duplicates: number; rejected: number }>("/checkoffs/expected", fd); if (fileRef.current) fileRef.current.value = ""; return `Expected deductions: ${r.accepted} added, ${r.duplicates} already present, ${r.rejected} rejected.`; });
  }
  function addRemittance(e: FormEvent) {
    e.preventDefault();
    const m = parseMinor(rem.amount, cur);
    if (m === null || m <= 0) { setMsg({ kind: "error", text: "Enter a valid positive amount, e.g. 25000.00" }); return; }
    void run("rem", async () => { await api.post("/checkoffs/remittances", { employer_ref: rem.employer_ref, period: rem.period, amount_minor: m }); setRem({ employer_ref: "", period: "", amount: "" }); return "Remittance recorded."; });
  }

  return (
    <>
      <PageHeader title="Employer check-offs" subtitle="Expected payroll deductions vs. employer remittances received"
        actions={can("checkoff:write") ? <Button variant="secondary" busy={busy === "exc"} onClick={() => run("exc", async () => { const r = await api.post<{ created: number }>("/checkoffs/raise-exceptions"); return `${r.created} unremitted-deduction exception(s) raised.`; })}>Raise exceptions for variances</Button> : undefined} />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      {sum.data && <div className="mb-4 grid grid-cols-3 gap-3"><Stat label="Expected" value={fmtMoney(sum.data.totals.expected_minor, cur)} /><Stat label="Received" value={fmtMoney(sum.data.totals.received_minor, cur)} /><Stat label="Variance" value={fmtMoney(sum.data.totals.variance_minor, cur)} tone={sum.data.totals.variance_minor < 0 ? "bad" : "good"} /></div>}
      <Card title="Employer / period reconciliation" actions={<Input aria-label="Period filter" placeholder="YYYY-MM" value={period} onChange={(e) => setPeriod(e.target.value)} className="w-28" />}>
        {sum.error && <ErrorBox error={sum.error} onRetry={sum.reload} />}
        {sum.loading && !sum.data ? <Spinner /> : (
          <Table head={["Employer", "Period", "Employees", "Expected", "Received", "Variance", "Status", ""]} empty="No check-off data yet. Upload expected deductions below.">
            {sum.data?.items.map((r) => (
              <tr key={r.employer_ref + r.period}><Td>{r.employer_ref}<div className="text-xs text-slate-500">{r.employer_name}</div></Td><Td>{r.period}</Td><Td>{r.employees}</Td><Td>{fmtMoney(r.expected_minor, cur)}</Td><Td>{fmtMoney(r.received_minor, cur)}</Td><Td className={r.variance_minor < 0 ? "text-red-600" : ""}>{fmtMoney(r.variance_minor, cur)}</Td><Td><Badge value={r.status} /></Td>
                <Td>{can("checkoff:write") && <Button variant="ghost" busy={busy === "al" + r.employer_ref} onClick={() => run("al" + r.employer_ref, async () => { const x = await api.post<{ linked: number }>("/checkoffs/auto-link", { employer_ref: r.employer_ref, period: r.period }); return `${x.linked} incoming transaction(s) linked to ${r.employer_ref}.`; })}>Auto-link receipts</Button>}</Td></tr>
            ))}
          </Table>
        )}
      </Card>
      {can("checkoff:write") && (
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <Card title="Upload expected deductions (CSV)">
            <p className="mb-2 text-xs text-slate-500">Columns: employer_ref, employer_name (optional), employee_ref, period (YYYY-MM), expected_amount. Re-uploading is safe.</p>
            <div className="flex items-center gap-2"><input ref={fileRef} type="file" accept=".csv" aria-label="Expected deductions CSV" className="text-sm" /><Button busy={busy === "up"} onClick={upload}>Upload</Button></div>
          </Card>
          <Card title="Record a remittance manually">
            <form onSubmit={addRemittance} className="grid grid-cols-3 items-end gap-2">
              <Field label="Employer ref"><Input required value={rem.employer_ref} onChange={(e) => setRem({ ...rem, employer_ref: e.target.value })} /></Field>
              <Field label="Period"><Input required placeholder="YYYY-MM" pattern="\d{4}-(0[1-9]|1[0-2])" value={rem.period} onChange={(e) => setRem({ ...rem, period: e.target.value })} /></Field>
              <Field label={`Amount (${cur})`}><Input required inputMode="decimal" value={rem.amount} onChange={(e) => setRem({ ...rem, amount: e.target.value })} /></Field>
              <Button type="submit" busy={busy === "rem"} className="col-span-3">Add remittance</Button>
            </form>
          </Card>
        </div>
      )}
    </>
  );
}
