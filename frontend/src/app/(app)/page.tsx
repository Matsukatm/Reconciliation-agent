"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtMoney, titleCase } from "@/lib/format";
import { Alert, BarChart, Button, Card, ErrorBox, LineChart, PageHeader, Select, Spinner, Stat, useLoad, errMsg } from "@/components/ui";
import type { Dashboard, ReconStats } from "@/types/api";

export default function DashboardPage() {
  const { can } = useAuth();
  const [days, setDays] = useState(14);
  const { data: d, error, loading, reload } = useLoad(() => api.get<Dashboard>("/dashboard", { days }), [days]);
  const [running, setRunning] = useState(false);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);

  async function run() {
    setRunning(true);
    setMsg(null);
    try {
      const r = await api.post<{ stats: ReconStats }>("/reconciliation/run");
      setMsg({ kind: "success", text: `Reconciliation finished: ${r.stats.confirmed ?? 0} matched, ${r.stats.proposed ?? 0} proposed, ${r.stats.exceptions_created ?? 0} new exceptions.` });
      await reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setRunning(false);
    }
  }

  return (
    <>
      <PageHeader title="Dashboard" subtitle="Reconciliation health for your organisation"
        actions={<>
          <Select aria-label="Trend window" value={days} onChange={(e) => setDays(Number(e.target.value))} className="w-32"><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></Select>
          {can("recon:run") && <Button busy={running} onClick={run}>Run reconciliation</Button>}
        </>} />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      {error && <ErrorBox error={error} onRetry={reload} />}
      {loading && !d && <Spinner />}
      {d && (
        <div className="space-y-4">
          {d.totals.transactions === 0 && <Alert kind="info">No transactions yet. <Link href="/imports" className="underline">Import a statement and a ledger</Link> or follow the <Link href="/onboarding" className="underline">guided setup</Link>.</Alert>}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Match rate (count)" value={`${d.totals.match_rate_count}%`} sub={`${d.totals.matched} of ${d.totals.transactions} transactions`} tone={d.totals.match_rate_count >= 90 ? "good" : "warn"} />
            <Stat label="Match rate (value)" value={`${d.totals.match_rate_value}%`} />
            <Stat label="Open exceptions" value={d.exceptions.open} sub={`${d.exceptions.overdue} past SLA`} tone={d.exceptions.overdue ? "bad" : undefined} />
            <Stat label="Value at risk" value={fmtMoney(d.exceptions.value_at_risk_minor, d.currency)} sub={`${d.totals.proposed} match proposals awaiting review`} />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Open exceptions by type">
              <BarChart data={Object.entries(d.exceptions.by_type).map(([k, v]) => ({ label: titleCase(k), value: v.count }))} />
            </Card>
            <Card title="Open exceptions by age (days)">
              <BarChart color="#d97706" data={Object.entries(d.exceptions.by_age).map(([k, v]) => ({ label: `${k} days`, value: v.count }))} />
            </Card>
          </div>
          <Card title={`Daily trend (last ${days} days)`}>
            <LineChart labels={d.trend.map((t) => t.date)} series={[
              { name: "Imported", color: "#2563eb", values: d.trend.map((t) => t.imported) },
              { name: "Match groups", color: "#16a34a", values: d.trend.map((t) => t.matched_groups) },
              { name: "Exceptions raised", color: "#dc2626", values: d.trend.map((t) => t.exceptions_raised) }]} />
          </Card>
          <Card title="Value at risk by exception type">
            <BarChart color="#7c3aed" format={(n) => fmtMoney(n, d.currency)} data={Object.entries(d.exceptions.by_type).map(([k, v]) => ({ label: titleCase(k), value: v.value_minor }))} />
          </Card>
        </div>
      )}
    </>
  );
}
