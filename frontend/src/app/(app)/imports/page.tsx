"use client";
import { FormEvent, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate, fmtMoney } from "@/lib/format";
import { Alert, Badge, Button, Card, ErrorBox, Field, Modal, PageHeader, Pagination, Select, Spinner, Table, Td, useLoad, errMsg } from "@/components/ui";
import type { ImportBatch, ImportSummary, List, RawRow, Source, Txn } from "@/types/api";

export default function ImportsPage() {
  const { can, session } = useAuth();
  const tz = session?.org.timezone;
  const [page, setPage] = useState(1);
  const sources = useLoad(() => api.get<{ items: Source[] }>("/sources"), []);
  const batches = useLoad(() => api.get<List<ImportBatch>>("/imports", { page, per_page: 15 }), [page]);
  const [sourceId, setSourceId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ImportSummary | null>(null);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<ImportBatch | null>(null);
  const [txnView, setTxnView] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const srcName = (id: number) => sources.data?.items.find((s) => s.id === id)?.name ?? `#${id}`;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!file || !sourceId) return;
    setBusy(true); setError(""); setResult(null);
    try {
      const fd = new FormData();
      fd.append("source_id", sourceId);
      fd.append("file", file);
      setResult(await api.upload<ImportSummary>("/imports", fd));
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      setPage(1);
      await batches.reload();
    } catch (err) {
      setError(errMsg(err));
    } finally { setBusy(false); }
  }

  return (
    <>
      <PageHeader title="Imports" subtitle="Upload CSV or XLSX statements and ledger exports. Re-uploading the same file is safe." actions={<Button variant="secondary" onClick={() => setTxnView(true)}>Browse transactions</Button>} />
      {can("imports:write") ? (
        <Card title="Upload a file" className="mb-4">
          {sources.data && sources.data.items.length === 0 && <Alert kind="warn">No sources configured yet. Create the standard sources on the <a className="underline" href="/onboarding">Onboarding page</a>.</Alert>}
          <form onSubmit={submit} className="grid gap-3 md:grid-cols-[1fr_1fr_auto] md:items-end">
            <Field label="Source"><Select required value={sourceId} onChange={(e) => setSourceId(e.target.value)}><option value="">Select a source…</option>{sources.data?.items.filter((s) => s.is_active).map((s) => <option key={s.id} value={s.id}>{s.name} ({s.source_type})</option>)}</Select></Field>
            <Field label="File (.csv or .xlsx, max 10 MB)"><input ref={fileRef} type="file" required accept=".csv,.xlsx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="w-full text-sm" /></Field>
            <Button type="submit" busy={busy} disabled={!file || !sourceId}>Import</Button>
          </form>
          {error && <div className="mt-3"><Alert>{error}</Alert></div>}
          {result && (
            <div className="mt-3">
              <Alert kind={result.duplicate_file ? "info" : result.rejected ? "warn" : "success"}>
                {result.duplicate_file ? "This exact file was already imported — nothing was added." : `Imported ${result.filename}: ${result.accepted} accepted, ${result.duplicates} duplicates skipped, ${result.rejected} rejected.`}
              </Alert>
              {result.errors.length > 0 && <Table head={["Row", "Problem"]}>{result.errors.slice(0, 10).map((e) => <tr key={e.row}><Td>{e.row}</Td><Td>{e.error}</Td></tr>)}</Table>}
            </div>
          )}
        </Card>
      ) : <Alert kind="info">Your role can view imports but not upload files.</Alert>}
      <Card title="Import history">
        {batches.error && <ErrorBox error={batches.error} onRetry={batches.reload} />}
        {batches.loading && !batches.data ? <Spinner /> : (
          <>
            <Table head={["#", "File", "Source", "Status", "Accepted", "Duplicates", "Rejected", "When", ""]} empty="No imports yet.">
              {batches.data?.items.map((b) => (
                <tr key={b.id}><Td>{b.id}</Td><Td className="max-w-[16rem] truncate" >{b.filename}{b.is_demo && <span className="ml-1 text-xs text-amber-700">(demo)</span>}</Td><Td>{srcName(b.source_id)}</Td><Td><Badge value={b.status} /></Td><Td>{b.accepted_rows}</Td><Td>{b.duplicate_rows}</Td><Td>{b.rejected_rows}</Td><Td>{fmtDate(b.created_at, tz)}</Td><Td><Button variant="ghost" onClick={() => setDetail(b)}>Details</Button></Td></tr>
              ))}
            </Table>
            {batches.data && <Pagination page={page} perPage={15} total={batches.data.total} onPage={setPage} />}
          </>
        )}
      </Card>
      {detail && <BatchModal batch={detail} onClose={() => setDetail(null)} />}
      {txnView && <TxnModal sources={sources.data?.items ?? []} onClose={() => setTxnView(false)} />}
    </>
  );
}

function BatchModal({ batch, onClose }: { batch: ImportBatch; onClose: () => void }) {
  const [errorsOnly, setErrorsOnly] = useState(batch.rejected_rows > 0);
  const rows = useLoad(() => api.get<List<RawRow>>(`/imports/${batch.id}/rows`, { errors_only: errorsOnly ? 1 : undefined, per_page: 50 }), [errorsOnly]);
  return (
    <Modal title={`Import #${batch.id} — ${batch.filename}`} onClose={onClose} wide>
      <p className="mb-2 break-all text-xs text-slate-500">SHA-256: {batch.content_hash}</p>
      <label className="mb-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} /> Show rejected rows only</label>
      {rows.loading ? <Spinner /> : rows.error ? <ErrorBox error={rows.error} /> : (
        <Table head={["Row", "Raw data", "Result"]} empty="No rows.">
          {rows.data?.items.map((r) => <tr key={r.row_number}><Td>{r.row_number}</Td><Td className="max-w-md break-words font-mono text-xs">{JSON.stringify(r.raw)}</Td><Td>{r.error ? <span className="text-red-600">{r.error}</span> : <Badge value="completed">ok</Badge>}</Td></tr>)}
        </Table>
      )}
    </Modal>
  );
}

function TxnModal({ sources, onClose }: { sources: Source[]; onClose: () => void }) {
  const { session } = useAuth();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const t = useLoad(() => api.get<List<Txn>>("/transactions", { q, status, page, per_page: 20 }), [q, status, page]);
  return (
    <Modal title="Transactions" onClose={onClose} wide>
      <div className="mb-3 grid grid-cols-2 gap-2">
        <input aria-label="Search" placeholder="Search reference, name, narration…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} className="rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
        <Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}><option value="">All statuses</option>{["unmatched", "proposed", "matched", "resolved", "excluded"].map((s) => <option key={s}>{s}</option>)}</Select>
      </div>
      {t.error && <ErrorBox error={t.error} onRetry={t.reload} />}
      {t.loading && !t.data ? <Spinner /> : (
        <>
          <Table head={["ID", "Source", "Reference", "Date", "Amount (minor)", "Counterparty", "Status"]} empty="No transactions match.">
            {t.data?.items.map((x) => <tr key={x.id}><Td>{x.id}</Td><Td>{sources.find((s) => s.id === x.source_id)?.name}</Td><Td>{x.ext_ref || "—"}</Td><Td>{fmtDate(x.occurred_at, session?.org.timezone)}</Td><Td className={x.amount_minor < 0 ? "text-red-600" : ""}>{fmtMoney(x.amount_minor, x.currency)}</Td><Td>{x.counterparty || "—"}</Td><Td><Badge value={x.reconciliation_status} /></Td></tr>)}
          </Table>
          {t.data && <Pagination page={page} perPage={20} total={t.data.total} onPage={setPage} />}
        </>
      )}
    </Modal>
  );
}
