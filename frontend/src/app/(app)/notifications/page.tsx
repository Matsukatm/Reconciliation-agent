"use client";
import { FormEvent, useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate } from "@/lib/format";
import { Alert, Badge, Button, Card, ErrorBox, Field, Input, PageHeader, Pagination, Select, Spinner, Table, Td, useLoad, errMsg } from "@/components/ui";
import type { List, NotifSetting, Notification, ReportSchedule } from "@/types/api";

const REPORTS = ["daily_summary", "ageing", "variance"];

export default function NotificationsPage() {
  const { can, session } = useAuth();
  const tz = session?.org.timezone;
  const [page, setPage] = useState(1);
  const log = useLoad(() => api.get<List<Notification>>("/notifications", { page, per_page: 15 }), [page]);
  const settings = useLoad(() => api.get<{ items: NotifSetting[] }>("/notifications/settings"), []);
  const channels = useLoad(() => api.get<{ email: { configured: boolean }; whatsapp: { configured: boolean } }>("/notifications/channels"), []);
  const schedules = useLoad(() => api.get<{ items: ReportSchedule[] }>("/reports/schedules"), []);
  const [msg, setMsg] = useState<{ kind: "success" | "error" | "info"; text: string } | null>(null);
  const [ns, setNs] = useState({ channel: "email", recipient: "" });
  const [test, setTest] = useState({ channel: "email", recipient: "" });
  const [sch, setSch] = useState({ report_type: "daily_summary", channel: "email", recipients: "", hour_local: 7 });
  const [run, setRun] = useState({ report_type: "daily_summary", channel: "email", recipients: "" });
  const [busy, setBusy] = useState("");

  async function go(name: string, fn: () => Promise<string>, reload: (() => Promise<void>)[] = []) {
    setBusy(name); setMsg(null);
    try { setMsg({ kind: "success", text: await fn() }); await Promise.all(reload.map((r) => r())); } catch (e) { setMsg({ kind: "error", text: errMsg(e) }); } finally { setBusy(""); }
  }
  const list = (s: string) => s.split(/[,\s]+/).filter(Boolean);

  return (
    <>
      <PageHeader title="Notifications & reports" subtitle="SLA breach alerts, scheduled reports and delivery status (e-mail and WhatsApp)" />
      {msg && <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      <div className="mb-4 grid gap-3 md:grid-cols-2">
        <Card title="Channels (configured on the server)">
          {channels.data ? <ul className="text-sm"><li>E-mail (SMTP): <Badge value={channels.data.email.configured ? "active" : "failed"}>{channels.data.email.configured ? "configured" : "not configured"}</Badge></li><li className="mt-1">WhatsApp Cloud API: <Badge value={channels.data.whatsapp.configured ? "active" : "failed"}>{channels.data.whatsapp.configured ? "configured" : "not configured"}</Badge></li></ul> : <Spinner />}
          {can("notif:test") && (
            <form className="mt-3 flex flex-wrap gap-2" onSubmit={(e: FormEvent) => { e.preventDefault(); void go("test", async () => { const r = await api.post<Notification>("/notifications/test", test); if (r.status !== "sent") throw new Error(`Test ${r.status}: ${r.last_error || "see log"}`); return "Test message sent."; }, [log.reload]); }}>
              <Select aria-label="Test channel" value={test.channel} onChange={(e) => setTest({ ...test, channel: e.target.value })} className="w-28"><option value="email">E-mail</option><option value="whatsapp">WhatsApp</option></Select>
              <Input aria-label="Test recipient" required placeholder={test.channel === "email" ? "name@example.com" : "2547XXXXXXXX"} value={test.recipient} onChange={(e) => setTest({ ...test, recipient: e.target.value })} className="min-w-0 flex-1" />
              <Button type="submit" variant="secondary" busy={busy === "test"}>Send test</Button>
            </form>
          )}
        </Card>
        <Card title="SLA breach alert recipients">
          {settings.error && <ErrorBox error={settings.error} />}
          <ul className="mb-2 space-y-1 text-sm">{settings.data?.items.length === 0 && <li className="text-slate-500">No recipients configured.</li>}{settings.data?.items.map((s) => <li key={s.id} className="flex items-center justify-between gap-2"><span className="truncate">{s.channel}: {s.recipient} {!s.enabled && <em className="text-slate-500">(disabled)</em>}</span>{can("notif:manage") && <span className="flex gap-1"><Button variant="ghost" onClick={() => go("tog" + s.id, async () => { await api.patch(`/notifications/settings/${s.id}`, { enabled: !s.enabled }); return "Updated."; }, [settings.reload])}>{s.enabled ? "Disable" : "Enable"}</Button><Button variant="ghost" onClick={() => go("del" + s.id, async () => { await api.del(`/notifications/settings/${s.id}`); return "Removed."; }, [settings.reload])}>Remove</Button></span>}</li>)}</ul>
          {can("notif:manage") && <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); void go("ns", async () => { await api.post("/notifications/settings", { ...ns, events: ["sla_breach"] }); setNs({ ...ns, recipient: "" }); return "Recipient added."; }, [settings.reload]); }}>
            <Select aria-label="Channel" value={ns.channel} onChange={(e) => setNs({ ...ns, channel: e.target.value })} className="w-28"><option value="email">E-mail</option><option value="whatsapp">WhatsApp</option></Select>
            <Input aria-label="Recipient" required value={ns.recipient} onChange={(e) => setNs({ ...ns, recipient: e.target.value })} className="min-w-0 flex-1" /><Button type="submit" busy={busy === "ns"}>Add</Button></form>}
        </Card>
      </div>
      <div className="mb-4 grid gap-3 md:grid-cols-2">
        <Card title="Scheduled reports">
          <ul className="mb-2 space-y-1 text-sm">{schedules.data?.items.length === 0 && <li className="text-slate-500">No schedules.</li>}{schedules.data?.items.map((s) => <li key={s.id} className="flex items-center justify-between gap-2"><span>{s.report_type.replace("_", " ")} → {s.channel} ({s.recipients.length}) daily at {String(s.hour_local).padStart(2, "0")}:00 {!s.enabled && <em>(off)</em>}</span>{can("reports:manage") && <span className="flex gap-1"><Button variant="ghost" onClick={() => go("st" + s.id, async () => { await api.patch(`/reports/schedules/${s.id}`, { enabled: !s.enabled }); return "Updated."; }, [schedules.reload])}>{s.enabled ? "Pause" : "Resume"}</Button><Button variant="ghost" onClick={() => go("sd" + s.id, async () => { await api.del(`/reports/schedules/${s.id}`); return "Schedule deleted."; }, [schedules.reload])}>Delete</Button></span>}</li>)}</ul>
          {can("reports:manage") && <form className="grid grid-cols-2 gap-2" onSubmit={(e) => { e.preventDefault(); void go("sch", async () => { await api.post("/reports/schedules", { ...sch, recipients: list(sch.recipients) }); return "Schedule created (times are in your organisation time zone)."; }, [schedules.reload]); }}>
            <Select aria-label="Report type" value={sch.report_type} onChange={(e) => setSch({ ...sch, report_type: e.target.value })}>{REPORTS.map((r) => <option key={r} value={r}>{r.replace("_", " ")}</option>)}</Select>
            <Select aria-label="Report channel" value={sch.channel} onChange={(e) => setSch({ ...sch, channel: e.target.value })}><option value="email">E-mail</option><option value="whatsapp">WhatsApp</option></Select>
            <Input aria-label="Recipients" required placeholder="Recipients, comma separated" value={sch.recipients} onChange={(e) => setSch({ ...sch, recipients: e.target.value })} />
            <Field label="Hour (local)"><Input type="number" min={0} max={23} value={sch.hour_local} onChange={(e) => setSch({ ...sch, hour_local: Number(e.target.value) })} /></Field>
            <Button type="submit" busy={busy === "sch"} className="col-span-2">Create schedule</Button></form>}
        </Card>
        {can("reports:run") && (
          <Card title="Run a report now">
            <form className="grid grid-cols-2 gap-2" onSubmit={(e) => { e.preventDefault(); void go("run", async () => { const r = await api.post<{ queued: number }>("/reports/run", { ...run, recipients: list(run.recipients) }); return `Report queued for ${r.queued} recipient(s); delivery status appears in the log below.`; }, [log.reload]); }}>
              <Select aria-label="Type" value={run.report_type} onChange={(e) => setRun({ ...run, report_type: e.target.value })}>{REPORTS.map((r) => <option key={r} value={r}>{r.replace("_", " ")}</option>)}</Select>
              <Select aria-label="Channel" value={run.channel} onChange={(e) => setRun({ ...run, channel: e.target.value })}><option value="email">E-mail</option><option value="whatsapp">WhatsApp</option></Select>
              <Input aria-label="Run recipients" required className="col-span-2" placeholder="Recipients, comma separated" value={run.recipients} onChange={(e) => setRun({ ...run, recipients: e.target.value })} />
              <Button type="submit" busy={busy === "run"} className="col-span-2">Run now</Button>
            </form>
          </Card>
        )}
      </div>
      <Card title="Delivery log" actions={<Button variant="secondary" onClick={() => void log.reload()}>Refresh</Button>}>
        {log.error && <ErrorBox error={log.error} onRetry={log.reload} />}
        {log.loading && !log.data ? <Spinner /> : (
          <>
            <Table head={["#", "Channel", "Recipient", "Subject", "Status", "Attempts", "Created", "Error", ""]} empty="No notifications yet.">
              {log.data?.items.map((n) => <tr key={n.id}><Td>{n.id}</Td><Td>{n.channel}</Td><Td className="max-w-[10rem] truncate">{n.recipient}</Td><Td className="max-w-xs truncate">{n.subject}</Td><Td><Badge value={n.status} /></Td><Td>{n.attempts}</Td><Td>{fmtDate(n.created_at, tz)}</Td><Td className="max-w-xs truncate text-xs text-red-600">{n.last_error}</Td>
                <Td>{can("notif:manage") && ["failed", "dead"].includes(n.status) && <Button variant="ghost" onClick={() => go("rt" + n.id, async () => { const r = await api.post<Notification>(`/notifications/${n.id}/retry`); return `Retry result: ${r.status}`; }, [log.reload])}>Retry</Button>}</Td></tr>)}
            </Table>
            {log.data && <Pagination page={page} perPage={15} total={log.data.total} onPage={setPage} />}
          </>
        )}
      </Card>
    </>
  );
}
