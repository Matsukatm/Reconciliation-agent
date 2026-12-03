"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate, fmtMoney, titleCase } from "@/lib/format";
import { Badge, Card, ErrorBox, PageHeader, Pagination, Select, Spinner, Table, Td, useLoad } from "@/components/ui";
import type { ExceptionRec, List } from "@/types/api";

const TYPES = ["unmatched", "amount_mismatch", "duplicate", "reversal", "wrong_reference", "timing", "fee_mismatch", "unremitted_deduction"];
const STATUSES = ["open", "assigned", "proposed", "approved", "posted", "closed"];

export default function ExceptionsPage() {
  const { session } = useAuth();
  const [f, setF] = useState({ status: "", type: "", mine: "", breached: "" });
  const [page, setPage] = useState(1);
  const list = useLoad(() => api.get<List<ExceptionRec>>("/exceptions", { ...f, page, per_page: 20 }), [f, page]);
  const set = (k: string) => (e: { target: { value: string } }) => { setF({ ...f, [k]: e.target.value }); setPage(1); };
  return (
    <>
      <PageHeader title="Exceptions" subtitle="Investigate, assign, propose and resolve reconciliation exceptions" />
      <Card>
        <div className="mb-3 grid grid-cols-2 gap-2 md:grid-cols-4">
          <Select aria-label="Status" value={f.status} onChange={set("status")}><option value="">All statuses</option>{STATUSES.map((s) => <option key={s}>{s}</option>)}</Select>
          <Select aria-label="Type" value={f.type} onChange={set("type")}><option value="">All types</option>{TYPES.map((s) => <option key={s} value={s}>{titleCase(s)}</option>)}</Select>
          <Select aria-label="Assignment" value={f.mine} onChange={set("mine")}><option value="">Anyone</option><option value="1">Assigned to me</option></Select>
          <Select aria-label="SLA" value={f.breached} onChange={set("breached")}><option value="">Any SLA state</option><option value="1">Past SLA only</option></Select>
        </div>
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {list.loading && !list.data ? <Spinner /> : (
          <>
            <Table head={["#", "Type", "Title", "Amount", "Status", "Age", "SLA due", ""]} empty="No exceptions match these filters.">
              {list.data?.items.map((e) => (
                <tr key={e.id}>
                  <Td>{e.id}</Td><Td>{titleCase(e.type)}</Td><Td className="max-w-xs truncate" >{e.title}</Td>
                  <Td className={e.amount_minor < 0 ? "text-red-600" : ""}>{fmtMoney(e.amount_minor, e.currency)}</Td>
                  <Td><Badge value={e.status} />{e.sla_breached && <span className="ml-1 rounded bg-red-100 px-1 text-xs text-red-700">SLA</span>}</Td>
                  <Td>{e.age_hours === null ? "—" : e.age_hours < 48 ? `${e.age_hours}h` : `${Math.floor(e.age_hours / 24)}d`}</Td>
                  <Td>{fmtDate(e.due_at, session?.org.timezone)}</Td>
                  <Td><Link className="text-brand-600 underline" href={`/exceptions/${e.id}`}>Open</Link></Td>
                </tr>
              ))}
            </Table>
            {list.data && <Pagination page={page} perPage={20} total={list.data.total} onPage={setPage} />}
          </>
        )}
      </Card>
    </>
  );
}
