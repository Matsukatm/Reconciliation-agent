"use client";
import { useState } from "react";
import { api, download } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate } from "@/lib/format";
import { Alert, Button, Card, ErrorBox, Input, Modal, PageHeader, Pagination, Spinner, Table, Td, useLoad, errMsg } from "@/components/ui";
import type { AuditEntry, ChainResult, List } from "@/types/api";

export default function AuditPage() {
  const { can, session } = useAuth();
  const [f, setF] = useState({ action: "", entity_type: "", date_from: "", date_to: "" });
  const [applied, setApplied] = useState(f);
  const [page, setPage] = useState(1);
  const list = useLoad(() => api.get<List<AuditEntry>>("/audit", { ...applied, page, per_page: 25 }), [applied, page]);
  const [chain, setChain] = useState<ChainResult | null>(null);
  const [sel, setSel] = useState<AuditEntry | null>(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  async function verify() {
    setBusy(true); setMsg("");
    try { setChain(await api.get<ChainResult>("/audit/verify")); } catch (e) { setMsg(errMsg(e)); } finally { setBusy(false); }
  }
  const exp = (format: "csv" | "pdf") => download("/audit/export", { ...applied, format }, `audit_log.${format}`).catch((e) => setMsg(errMsg(e)));

  return (
    <>
      <PageHeader title="Audit & evidence" subtitle="Append-only, hash-chained log. Every entry links to the previous one; tampering is detectable."
        actions={<><Button variant="secondary" busy={busy} onClick={verify}>Verify integrity</Button>{can("audit:export") && <><Button variant="secondary" onClick={() => exp("csv")}>Export CSV</Button><Button variant="secondary" onClick={() => exp("pdf")}>Export PDF</Button></>}</>} />
      {msg && <Alert onClose={() => setMsg("")}>{msg}</Alert>}
      {chain && <Alert kind={chain.ok ? "success" : "error"} onClose={() => setChain(null)}>{chain.ok ? `Chain intact: ${chain.checked} entries verified. Head ${chain.head_hash.slice(0, 16)}…` : `INTEGRITY FAILURE at entry #${chain.first_bad_seq}: ${chain.reason}`}</Alert>}
      <Card>
        <form className="mb-3 grid grid-cols-2 gap-2 md:grid-cols-5" onSubmit={(e) => { e.preventDefault(); setApplied(f); setPage(1); }}>
          <Input aria-label="Action" placeholder="Action (e.g. exception.posted)" value={f.action} onChange={(e) => setF({ ...f, action: e.target.value })} />
          <Input aria-label="Entity type" placeholder="Entity type" value={f.entity_type} onChange={(e) => setF({ ...f, entity_type: e.target.value })} />
          <Input aria-label="From date" type="date" value={f.date_from} onChange={(e) => setF({ ...f, date_from: e.target.value })} />
          <Input aria-label="To date" type="date" value={f.date_to} onChange={(e) => setF({ ...f, date_to: e.target.value })} />
          <Button type="submit">Filter</Button>
        </form>
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {list.loading && !list.data ? <Spinner /> : (
          <>
            <Table head={["Seq", "Time", "Actor", "Action", "Entity", "Hash", ""]} empty="No audit entries match.">
              {list.data?.items.map((a) => <tr key={a.id}><Td>{a.seq}</Td><Td>{fmtDate(a.ts, session?.org.timezone)}</Td><Td>{a.actor_email}</Td><Td>{a.action}</Td><Td>{a.entity_type} {a.entity_id}</Td><Td className="font-mono text-xs">{a.hash.slice(0, 10)}…</Td><Td><Button variant="ghost" onClick={() => setSel(a)}>Inspect</Button></Td></tr>)}
            </Table>
            {list.data && <Pagination page={page} perPage={25} total={list.data.total} onPage={setPage} />}
          </>
        )}
      </Card>
      {sel && (
        <Modal title={`Audit entry #${sel.seq}`} onClose={() => setSel(null)} wide>
          <p className="mb-2 text-sm">{sel.action} on {sel.entity_type} {sel.entity_id} by {sel.actor_email} at {fmtDate(sel.ts, session?.org.timezone)}</p>
          <div className="grid gap-3 md:grid-cols-2"><div><h3 className="mb-1 text-xs font-semibold uppercase text-slate-500">Before</h3><pre className="max-h-64 overflow-auto rounded bg-slate-50 p-2 text-xs">{sel.before_json ? JSON.stringify(sel.before_json, null, 2) : "—"}</pre></div><div><h3 className="mb-1 text-xs font-semibold uppercase text-slate-500">After</h3><pre className="max-h-64 overflow-auto rounded bg-slate-50 p-2 text-xs">{sel.after_json ? JSON.stringify(sel.after_json, null, 2) : "—"}</pre></div></div>
          <p className="mt-3 break-all font-mono text-xs text-slate-500">prev: {sel.prev_hash}<br />hash: {sel.hash}</p>
        </Modal>
      )}
    </>
  );
}
