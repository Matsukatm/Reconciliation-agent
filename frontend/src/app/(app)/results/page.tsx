"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate, fmtMoney } from "@/lib/format";
import { Alert, Badge, Button, Card, Confirm, ErrorBox, Field, Input, Modal, PageHeader, Pagination, Select, Spinner, Table, Td, useLoad, errMsg } from "@/components/ui";
import type { List, MatchGroup, ReconStats } from "@/types/api";

const STAGES: Record<number, string> = { 0: "S0 Reference", 1: "S1 Composite", 2: "S2 Tolerance", 3: "S3 Split/batch", 4: "S4 Fuzzy (proposal)", 9: "Manual" };

export default function ResultsPage() {
  const { can, session } = useAuth();
  const cur = session?.org.currency ?? "KES";
  const [status, setStatus] = useState("");
  const [stage, setStage] = useState("");
  const [page, setPage] = useState(1);
  const list = useLoad(() => api.get<List<MatchGroup>>("/matches", { status, stage, page, per_page: 15 }), [status, stage, page]);
  const [open, setOpen] = useState<MatchGroup | null>(null);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [running, setRunning] = useState(false);

  async function run() {
    setRunning(true);
    try {
      const r = await api.post<{ stats: ReconStats }>("/reconciliation/run");
      setMsg({ kind: "success", text: `Run complete: ${r.stats.confirmed ?? 0} confirmed, ${r.stats.proposed ?? 0} proposed, ${r.stats.left_unmatched ?? 0} left unmatched.` });
      await list.reload();
    } catch (e) { setMsg({ kind: "error", text: errMsg(e) }); } finally { setRunning(false); }
  }

  return (
    <>
      <PageHeader title="Match results" subtitle="Deterministic matches, split/batch matches and fuzzy proposals (which always need a human decision)"
        actions={can("recon:run") ? <Button busy={running} onClick={run}>Run reconciliation</Button> : undefined} />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      <Card>
        <div className="mb-3 grid grid-cols-2 gap-2 md:w-96">
          <Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}><option value="">All statuses</option>{["confirmed", "proposed", "rejected", "invalidated"].map((s) => <option key={s}>{s}</option>)}</Select>
          <Select aria-label="Stage" value={stage} onChange={(e) => { setStage(e.target.value); setPage(1); }}><option value="">All stages</option>{Object.entries(STAGES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
        </div>
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {list.loading && !list.data ? <Spinner /> : (
          <>
            <Table head={["#", "Stage / rule", "Type", "Score", "Status", "Legs", "Created", ""]} empty="No matches yet. Import data and run a reconciliation.">
              {list.data?.items.map((m) => (
                <tr key={m.id}><Td>{m.id}</Td><Td>{STAGES[m.stage] ?? m.stage}<div className="text-xs text-slate-500">{m.rule_id}</div></Td><Td>{m.match_type.replace(/_/g, "-")}</Td><Td>{m.score}</Td><Td><Badge value={m.status} /></Td><Td>{m.legs.length}</Td><Td>{fmtDate(m.created_at, session?.org.timezone)}</Td><Td><Button variant="ghost" onClick={async () => setOpen(await api.get<MatchGroup>(`/matches/${m.id}`))}>Evidence</Button></Td></tr>
              ))}
            </Table>
            {list.data && <Pagination page={page} perPage={15} total={list.data.total} onPage={setPage} />}
          </>
        )}
      </Card>
      {open && <MatchModal m={open} cur={cur} onClose={() => setOpen(null)} onChanged={async () => { setOpen(null); await list.reload(); }} />}
    </>
  );
}

function MatchModal({ m, cur, onClose, onChanged }: { m: MatchGroup; cur: string; onClose: () => void; onChanged: () => Promise<void> }) {
  const { can } = useAuth();
  const [err, setErr] = useState("");
  const [reason, setReason] = useState("");
  const [confirmInv, setConfirmInv] = useState(false);
  async function act(path: string, body?: unknown) {
    setErr("");
    try { await api.post(`/matches/${m.id}/${path}`, body); await onChanged(); } catch (e) { setErr(errMsg(e)); }
  }
  const ev = m.evidence as { similarity?: Record<string, number>; criteria?: Record<string, unknown>; ledger_sum?: number; external_sum?: number };
  return (
    <Modal title={`Match #${m.id} — ${STAGES[m.stage] ?? m.stage}`} onClose={onClose} wide>
      {err && <Alert>{err}</Alert>}
      {m.status === "proposed" && <Alert kind="warn">Fuzzy proposal — nothing is matched until you confirm.</Alert>}
      <div className="mb-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-4"><div><div className="text-xs text-slate-500">Status</div><Badge value={m.status} /></div><div><div className="text-xs text-slate-500">Rule</div>{m.rule_id}</div><div><div className="text-xs text-slate-500">Score</div>{m.score}</div><div><div className="text-xs text-slate-500">Sums (ledger / statement)</div>{fmtMoney(ev.ledger_sum ?? 0, cur)} / {fmtMoney(ev.external_sum ?? 0, cur)}</div></div>
      <Table head={["Side", "ID", "Reference", "Counterparty", "Amount", "Date"]}>
        {m.transactions?.map((t) => <tr key={t.id}><Td>{m.legs.find((l) => l.transaction_id === t.id)?.side}</Td><Td>{t.id}</Td><Td>{t.ext_ref || "—"}</Td><Td>{t.counterparty || "—"}</Td><Td>{fmtMoney(t.amount_minor, t.currency)}</Td><Td>{fmtDate(t.occurred_at)}</Td></tr>)}
      </Table>
      <h3 className="mb-1 mt-3 text-sm font-semibold">Evidence</h3>
      {ev.similarity && <p className="mb-1 text-sm">Similarity — name {ev.similarity.name}, narration {ev.similarity.narration}, reference {ev.similarity.reference} (0–100)</p>}
      <pre className="max-h-40 overflow-auto rounded bg-slate-50 p-2 text-xs">{JSON.stringify(m.evidence, null, 2)}</pre>
      <div className="mt-4 flex flex-wrap justify-end gap-2">
        {m.status === "proposed" && can("match:confirm") && <><Button variant="secondary" onClick={() => act("reject")}>Reject</Button><Button onClick={() => act("confirm")}>Confirm match</Button></>}
        {m.status === "confirmed" && can("match:invalidate") && <Button variant="danger" onClick={() => setConfirmInv(true)}>Invalidate…</Button>}
      </div>
      {confirmInv && (
        <Confirm title="Invalidate this match?" danger confirmLabel="Invalidate" onCancel={() => setConfirmInv(false)} onConfirm={async () => { if (!reason.trim()) { setErr("A reason is required"); setConfirmInv(false); return; } await act("invalidate", { reason }); }}
          message={<><p className="mb-2">The transactions return to “unmatched” and will be re-evaluated on the next run. This is recorded in the audit log.</p><Field label="Reason"><Input value={reason} onChange={(e) => setReason(e.target.value)} /></Field></>} />
      )}
    </Modal>
  );
}
