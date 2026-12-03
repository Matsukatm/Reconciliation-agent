"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate, fmtMoney, titleCase } from "@/lib/format";
import { Alert, Badge, Button, Card, ErrorBox, Field, Modal, PageHeader, Pagination, Select, Spinner, Table, Td, Textarea, useLoad, errMsg } from "@/components/ui";
import type { Approval, List } from "@/types/api";

export default function ApprovalsPage() {
  const { session } = useAuth();
  const [status, setStatus] = useState("pending");
  const [page, setPage] = useState(1);
  const list = useLoad(() => api.get<List<Approval> & { threshold_minor: number }>("/approvals", { status, page, per_page: 20 }), [status, page]);
  const [dlg, setDlg] = useState<{ a: Approval; mode: "approve" | "reject" } | null>(null);
  const [note, setNote] = useState("");
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const cur = session?.org.currency ?? "KES";

  async function decide() {
    if (!dlg) return;
    setBusy(true);
    try {
      await api.post(`/approvals/${dlg.a.id}/${dlg.mode}`, { note });
      setMsg({ kind: "success", text: dlg.mode === "approve" ? "Approved. The exception can now be posted." : "Rejected and returned to the exception owner." });
      setDlg(null); setNote("");
      await list.reload();
    } catch (e) { setMsg({ kind: "error", text: errMsg(e) }); setDlg(null); } finally { setBusy(false); }
  }

  return (
    <>
      <PageHeader title="Approvals" subtitle={list.data ? `Maker-checker threshold: ${fmtMoney(list.data.threshold_minor, cur)} — at or above this, write-offs and adjustments need a different approver than the proposer.` : undefined} />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      <Card actions={<Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }} className="w-36"><option value="pending">Pending</option><option value="approved">Approved</option><option value="rejected">Rejected</option><option value="">All</option></Select>}>
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {list.loading && !list.data ? <Spinner /> : (
          <>
            <Table head={["#", "Exception", "Action", "Amount", "Maker", "Checker rule", "Status", "Requested", ""]} empty="Nothing here.">
              {list.data?.items.map((a) => (
                <tr key={a.id}>
                  <Td>{a.id}</Td><Td><Link className="text-brand-600 underline" href={`/exceptions/${a.exception_id}`}>#{a.exception_id}</Link><div className="max-w-xs truncate text-xs text-slate-500">{a.exception_title}</div></Td>
                  <Td>{titleCase(a.action)}</Td><Td>{fmtMoney(a.amount_minor, cur)}</Td><Td>user #{a.maker_id}{a.maker_id === session?.user.id && <span className="text-xs text-slate-500"> (you)</span>}</Td>
                  <Td>{a.requires_checker ? <span className="text-amber-700">Different user required</span> : "Standard"}</Td><Td><Badge value={a.status} /></Td><Td>{fmtDate(a.created_at, session?.org.timezone)}</Td>
                  <Td>{a.status === "pending" && (a.can_decide ? <div className="flex gap-1"><Button onClick={() => setDlg({ a, mode: "approve" })}>Approve</Button><Button variant="secondary" onClick={() => setDlg({ a, mode: "reject" })}>Reject</Button></div> : <span className="text-xs text-slate-500">{a.requires_checker && a.maker_id === session?.user.id ? "You proposed this — another approver must decide" : "Approver role required"}</span>)}</Td>
                </tr>
              ))}
            </Table>
            {list.data && <Pagination page={page} perPage={20} total={list.data.total} onPage={setPage} />}
          </>
        )}
      </Card>
      {dlg && (
        <Modal title={`${dlg.mode === "approve" ? "Approve" : "Reject"} #${dlg.a.id}`} onClose={() => setDlg(null)}>
          <p className="mb-2 text-sm"><b>{titleCase(dlg.a.action)}</b> of {fmtMoney(dlg.a.amount_minor, cur)} on exception #{dlg.a.exception_id}.</p>
          <p className="mb-3 rounded bg-slate-50 p-2 text-sm text-slate-600">Maker’s note: {dlg.a.note}</p>
          <Field label={dlg.mode === "reject" ? "Reason (required)" : "Note (optional)"}><Textarea rows={3} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
          <div className="mt-4 flex justify-end gap-2"><Button variant="secondary" onClick={() => setDlg(null)}>Cancel</Button><Button busy={busy} variant={dlg.mode === "reject" ? "danger" : "primary"} disabled={dlg.mode === "reject" && !note.trim()} onClick={decide}>{dlg.mode === "approve" ? "Approve" : "Reject"}</Button></div>
        </Modal>
      )}
    </>
  );
}
