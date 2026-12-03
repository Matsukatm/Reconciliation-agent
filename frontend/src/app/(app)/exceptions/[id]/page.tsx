"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { FormEvent, useRef, useState } from "react";
import { api, download } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate, fmtMoney, parseMinor, titleCase } from "@/lib/format";
import { Alert, Badge, Button, Card, Confirm, ErrorBox, Field, Input, PageHeader, Select, Spinner, Table, Td, Textarea, useLoad, errMsg } from "@/components/ui";
import type { AiResult, ExceptionDetail, User } from "@/types/api";

const ACTIONS = [["write_off", "Write off"], ["adjustment", "Adjustment entry"], ["match_manual", "Link transactions manually"], ["dismiss", "Dismiss (not an issue)"]];

export default function ExceptionDetailPage() {
  const id = Number(useParams<{ id: string }>().id);
  const { can, session } = useAuth();
  const tz = session?.org.timezone;
  const d = useLoad(() => api.get<ExceptionDetail>(`/exceptions/${id}`), [id]);
  const users = useLoad(() => (can("users:read") ? api.get<{ items: User[] }>("/users") : Promise.resolve({ items: [] as User[] })), []);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState("");
  const [comment, setComment] = useState("");
  const [assignee, setAssignee] = useState("");
  const [prop, setProp] = useState({ action: "write_off", note: "", amount: "", txn_ids: "" });
  const [confirm, setConfirm] = useState<"" | "post" | "close">("");
  const fileRef = useRef<HTMLInputElement>(null);

  async function act(name: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(name); setMsg(null);
    try { await fn(); setMsg({ kind: "success", text: ok }); await d.reload(); } catch (e) { setMsg({ kind: "error", text: errMsg(e) }); } finally { setBusy(""); }
  }

  if (d.loading && !d.data) return <Spinner />;
  if (d.error) return <><Link href="/exceptions" className="text-sm underline">← Exceptions</Link><ErrorBox error={d.error} onRetry={d.reload} /></>;
  const e = d.data!;
  const pending = e.approvals.find((a) => a.status === "pending");
  const canWork = can("exc:work") && ["open", "assigned"].includes(e.status);
  const cur = e.currency;

  function submitProposal(ev: FormEvent) {
    ev.preventDefault();
    const body: Record<string, unknown> = { action: prop.action, note: prop.note };
    if (prop.amount) {
      const m = parseMinor(prop.amount, cur);
      if (m === null) { setMsg({ kind: "error", text: "Amount must look like 1234.50" }); return; }
      body.amount_minor = m;
    }
    if (prop.action === "match_manual") body.txn_ids = prop.txn_ids.split(/[ ,]+/).filter(Boolean).map(Number);
    void act("propose", () => api.post(`/exceptions/${id}/propose`, body), "Resolution proposed and sent for approval.");
  }

  return (
    <>
      <Link href="/exceptions" className="mb-2 inline-block text-sm text-brand-600 underline">← All exceptions</Link>
      <PageHeader title={`Exception #${e.id}: ${titleCase(e.type)}`} subtitle={e.title}
        actions={<>
          {can("audit:export") && <><Button variant="secondary" onClick={() => download(`/exceptions/${id}/evidence`, { format: "pdf" }, `exception_${id}_evidence.pdf`).catch((x) => setMsg({ kind: "error", text: errMsg(x) }))}>Evidence PDF</Button><Button variant="secondary" onClick={() => download(`/exceptions/${id}/evidence`, { format: "csv" }, `exception_${id}_evidence.csv`).catch((x) => setMsg({ kind: "error", text: errMsg(x) }))}>Evidence CSV</Button></>}
        </>} />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Card title="Summary">
            <dl className="grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
              <div><dt className="text-xs text-slate-500">Status</dt><dd><Badge value={e.status} /></dd></div>
              <div><dt className="text-xs text-slate-500">Amount</dt><dd className="font-medium">{fmtMoney(e.amount_minor, cur)}</dd></div>
              <div><dt className="text-xs text-slate-500">SLA due</dt><dd className={e.sla_breached ? "font-medium text-red-600" : ""}>{fmtDate(e.due_at, tz)}{e.sla_breached && " (breached)"}</dd></div>
              <div><dt className="text-xs text-slate-500">Assignee</dt><dd>{e.assignee_id ? users.data?.items.find((u) => u.id === e.assignee_id)?.email ?? `user #${e.assignee_id}` : "Unassigned"}</dd></div>
            </dl>
            {Object.keys(e.detail).length > 0 && <pre className="mt-3 max-h-32 overflow-auto rounded bg-slate-50 p-2 text-xs">{JSON.stringify(e.detail, null, 2)}</pre>}
          </Card>
          <Card title="Related transactions">
            <Table head={["ID", "Reference", "Counterparty", "Amount", "Date", "Status"]} empty="No linked transactions (e.g. check-off exception).">
              {e.transactions.map((t) => <tr key={t.id}><Td>{t.id}</Td><Td>{t.ext_ref || "—"}</Td><Td>{t.counterparty || "—"}</Td><Td>{fmtMoney(t.amount_minor, t.currency)}</Td><Td>{fmtDate(t.occurred_at, tz)}</Td><Td><Badge value={t.reconciliation_status} /></Td></tr>)}
            </Table>
          </Card>
          <Card title="Timeline">
            <ol className="space-y-2 text-sm">
              {e.events.map((ev) => <li key={ev.id} className="border-l-2 border-slate-200 pl-3"><span className="font-medium">{titleCase(ev.event_type)}</span>{ev.to_status && <> → <Badge value={ev.to_status} /></>}<span className="ml-2 text-xs text-slate-500">{fmtDate(ev.created_at, tz)} · {ev.actor_id ? `user #${ev.actor_id}` : "system"}</span></li>)}
            </ol>
          </Card>
          <Card title="Comments & evidence">
            <ul className="mb-3 space-y-2 text-sm">
              {e.comments.length === 0 && <li className="text-slate-500">No comments yet.</li>}
              {e.comments.map((c) => <li key={c.id} className="rounded bg-slate-50 p-2"><div className="whitespace-pre-wrap break-words">{c.body}</div><div className="text-xs text-slate-500">user #{c.user_id} · {fmtDate(c.created_at, tz)}</div></li>)}
            </ul>
            {can("exc:work") && (
              <form className="mb-4 flex gap-2" onSubmit={(ev) => { ev.preventDefault(); if (!comment.trim()) return; void act("comment", () => api.post(`/exceptions/${id}/comments`, { body: comment }), "Comment added.").then(() => setComment("")); }}>
                <Input aria-label="New comment" placeholder="Add a comment…" maxLength={4000} value={comment} onChange={(x) => setComment(x.target.value)} /><Button type="submit" busy={busy === "comment"}>Post</Button>
              </form>
            )}
            <h3 className="mb-1 text-sm font-semibold">Attachments</h3>
            <ul className="mb-2 space-y-1 text-sm">{e.attachments.length === 0 && <li className="text-slate-500">None.</li>}{e.attachments.map((a) => <li key={a.id}><button className="text-brand-600 underline" onClick={() => download(`/exceptions/${id}/attachments/${a.id}`, undefined, a.filename).catch((x) => setMsg({ kind: "error", text: errMsg(x) }))}>{a.filename}</button> <span className="text-xs text-slate-500">({Math.ceil(a.size_bytes / 1024)} KB · sha256 {a.sha256.slice(0, 10)}…)</span></li>)}</ul>
            {can("exc:work") && <div className="flex items-center gap-2"><input ref={fileRef} type="file" aria-label="Attachment" accept=".pdf,.png,.jpg,.jpeg,.csv,.txt,.xlsx" className="text-sm" /><Button variant="secondary" busy={busy === "attach"} onClick={() => { const f = fileRef.current?.files?.[0]; if (!f) return; const fd = new FormData(); fd.append("file", f); void act("attach", () => api.upload(`/exceptions/${id}/attachments`, fd), "Attachment uploaded.").then(() => { if (fileRef.current) fileRef.current.value = ""; }); }}>Upload</Button></div>}
          </Card>
        </div>

        <div className="space-y-4">
          <AiCard e={e} canUse={can("ai:use")} busy={busy === "ai"} onRun={() => act("ai", () => api.post(`/exceptions/${id}/ai-investigate`), "Analysis ready (advisory only).")} />
          {canWork && (
            <Card title="Assignment">
              <div className="flex gap-2">
                {can("users:read") ? <Select aria-label="Assignee" value={assignee} onChange={(x) => setAssignee(x.target.value)}><option value="">Select user…</option>{users.data?.items.filter((u) => u.is_active && u.role !== "auditor").map((u) => <option key={u.id} value={u.id}>{u.email} ({u.role})</option>)}</Select>
                  : <Input aria-label="Assignee user ID" inputMode="numeric" placeholder="User ID" value={assignee} onChange={(x) => setAssignee(x.target.value)} />}
                <Button disabled={!assignee} busy={busy === "assign"} onClick={() => act("assign", () => api.post(`/exceptions/${id}/assign`, { assignee_id: Number(assignee) }), "Assigned.")}>Assign</Button>
              </div>
            </Card>
          )}
          {can("exc:propose") && ["open", "assigned"].includes(e.status) && (
            <Card title="Propose resolution">
              <form onSubmit={submitProposal} className="space-y-3">
                <Field label="Action"><Select value={prop.action} onChange={(x) => setProp({ ...prop, action: x.target.value })}>{ACTIONS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select></Field>
                {prop.action !== "match_manual" && prop.action !== "dismiss" && <Field label={`Amount (${cur})`} hint="Leave blank to use the exception amount."><Input inputMode="decimal" placeholder={fmtMoney(Math.abs(e.amount_minor), cur).replace(cur + " ", "")} value={prop.amount} onChange={(x) => setProp({ ...prop, amount: x.target.value })} /></Field>}
                {prop.action === "match_manual" && <Field label="Transaction IDs to link" hint="Comma-separated, e.g. the IDs shown in Related transactions."><Input value={prop.txn_ids} onChange={(x) => setProp({ ...prop, txn_ids: x.target.value })} placeholder={[e.txn_id, e.related_txn_id].filter(Boolean).join(", ")} /></Field>}
                <Field label="Justification (required)"><Textarea required rows={3} maxLength={2000} value={prop.note} onChange={(x) => setProp({ ...prop, note: x.target.value })} /></Field>
                <Button type="submit" busy={busy === "propose"} className="w-full">Submit for approval</Button>
                <p className="text-xs text-slate-500">Write-offs and adjustments at or above {fmtMoney(session?.org.maker_checker_threshold_minor ?? 0, cur)} need a different user to approve.</p>
              </form>
            </Card>
          )}
          {e.proposal_json && (
            <Card title="Current proposal">
              <p className="text-sm"><b>{titleCase(e.proposal_json.action)}</b> · {fmtMoney(e.proposal_json.amount_minor, cur)}</p><p className="mt-1 whitespace-pre-wrap text-sm text-slate-600">{e.proposal_json.note}</p>
              {pending?.requires_checker && <p className="mt-2 text-xs text-amber-700">Maker-checker applies: approver must be someone other than user #{pending.maker_id}.</p>}
              <p className="mt-2 text-sm">{e.status === "proposed" ? <>Awaiting a decision on the <Link className="underline" href="/approvals">Approvals</Link> page.</> : null}</p>
            </Card>
          )}
          {can("exc:post") && e.status === "approved" && <Card title="Post resolution"><p className="mb-2 text-sm text-slate-600">Approved. Posting records the resolution once; repeating the request is safe.</p><Button className="w-full" onClick={() => setConfirm("post")}>Post resolution…</Button></Card>}
          {can("exc:post") && e.status === "posted" && <Card title="Close"><Button className="w-full" onClick={() => setConfirm("close")}>Close exception…</Button></Card>}
          {e.posting && <Card title="Posting"><p className="text-sm">{titleCase(e.posting.action)} · {fmtMoney(e.posting.amount_minor, cur)}<br /><span className="text-xs text-slate-500">{fmtDate(e.posting.posted_at, tz)} by user #{e.posting.posted_by}</span></p></Card>}
        </div>
      </div>
      {confirm && <Confirm title={confirm === "post" ? "Post this resolution?" : "Close this exception?"} confirmLabel={confirm === "post" ? "Post" : "Close"} message={confirm === "post" ? "This executes the approved resolution and cannot be undone." : "The exception will be marked closed."} onCancel={() => setConfirm("")} onConfirm={async () => { const c = confirm; setConfirm(""); await act(c, () => api.post(`/exceptions/${id}/${c}`), c === "post" ? "Resolution posted." : "Exception closed."); }} />}
    </>
  );
}

function AiCard({ e, canUse, busy, onRun }: { e: ExceptionDetail; canUse: boolean; busy: boolean; onRun: () => void }) {
  const ai: AiResult | null = e.ai_json;
  return (
    <Card title="AI assistant (advisory)" actions={canUse ? <Button variant="secondary" busy={busy} onClick={onRun}>{ai ? "Re-run" : "Investigate"}</Button> : undefined}>
      {!ai ? <p className="text-sm text-slate-500">No analysis yet. The assistant suggests a likely cause and candidate records; it can never approve, post or change anything.</p> : (
        <div className="space-y-1 text-sm">
          <div className="flex items-center gap-2"><Badge value={ai.mode === "ai" ? "active" : "pending"}>{ai.mode === "ai" ? "AI" : "Rules-only"}</Badge>{ai.result.low_confidence && <span className="text-xs text-amber-700">low confidence</span>}</div>
          <p><b>Likely cause:</b> {titleCase(ai.result.likely_cause)} ({Math.round(ai.result.confidence * 100)}%)</p>
          <p className="whitespace-pre-wrap text-slate-700">{ai.result.reasoning}</p>
          {ai.result.candidate_ids.length > 0 && <p><b>Candidate transaction IDs:</b> {ai.result.candidate_ids.join(", ")}</p>}
          {ai.result.fallback_reason && <p className="text-xs text-slate-500">Fallback reason: {ai.result.fallback_reason}</p>}
          <p className="text-xs italic text-slate-500">{ai.disclaimer}</p>
        </div>
      )}
    </Card>
  );
}
