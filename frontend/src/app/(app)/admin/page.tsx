"use client";
import { FormEvent, useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { fmtDate, fmtMoney, parseMinor } from "@/lib/format";
import { Alert, Badge, Button, Card, Confirm, ErrorBox, Field, Input, Modal, PageHeader, Select, Spinner, Table, Tabs, Td, useLoad, errMsg } from "@/components/ui";
import type { AliasSug, ApiKey, Org, RefRuleSug, Role, User, Webhook, WebhookDelivery } from "@/types/api";

const TABS = [["org", "Organisation"], ["users", "Users"], ["rules", "Learned rules"], ["keys", "API keys"], ["hooks", "Webhooks"], ["daraja", "M-Pesa Daraja"]].map(([key, label]) => ({ key, label }));
const SCOPES = ["transactions:read", "exceptions:read", "matches:read", "dashboard:read", "imports:write"];
const EVENTS = ["import.completed", "exception.created", "exception.status_changed", "match.confirmed", "sla.breached", "test.ping"];

type Msg = { kind: "success" | "error"; text: string } | null;

export default function AdminPage() {
  const [tab, setTab] = useState("org");
  return (
    <>
      <PageHeader title="Administration" subtitle="Organisation settings, people, rules and integrations (administrators only)" />
      <Tabs tabs={TABS} active={tab} onChange={setTab} />
      {tab === "org" && <OrgTab />}
      {tab === "users" && <UsersTab />}
      {tab === "rules" && <RulesTab />}
      {tab === "keys" && <KeysTab />}
      {tab === "hooks" && <HooksTab />}
      {tab === "daraja" && <DarajaTab />}
    </>
  );
}

function useMsg() {
  const [msg, setMsg] = useState<Msg>(null);
  const el = msg ? <Alert kind={msg.kind} onClose={() => setMsg(null)}>{msg.text}</Alert> : null;
  return { setMsg, el };
}

function OrgTab() {
  const { refresh } = useAuth();
  const org = useLoad(() => api.get<Org>("/org"), []);
  const { setMsg, el } = useMsg();
  const [f, setF] = useState<Record<string, string> | null>(null);
  const o = org.data;
  if (org.loading && !o) return <Spinner />;
  if (org.error) return <ErrorBox error={org.error} onRetry={org.reload} />;
  if (!o) return null;
  const m = o.settings.matching ?? {};
  const form = f ?? { name: o.name, timezone: o.timezone, sla_hours: String(o.sla_hours), threshold: (o.maker_checker_threshold_minor / 100).toFixed(2), date_window_days: String(m.date_window_days ?? 3), timing_days: String(m.timing_days ?? 5), amount_tolerance: ((m.amount_tolerance_minor ?? 0) / 100).toFixed(2), fuzzy_threshold: String(m.fuzzy_threshold ?? 60) };
  const set = (k: string) => (e: { target: { value: string } }) => setF({ ...form, [k]: e.target.value });

  async function save(e: FormEvent) {
    e.preventDefault();
    const thr = parseMinor(form.threshold, o!.currency), tol = parseMinor(form.amount_tolerance, o!.currency);
    if (thr === null || tol === null) { setMsg({ kind: "error", text: "Amounts must look like 1000.00" }); return; }
    try {
      await api.patch("/org", { name: form.name, timezone: form.timezone, sla_hours: Number(form.sla_hours), maker_checker_threshold_minor: thr,
        matching: { date_window_days: Number(form.date_window_days), timing_days: Number(form.timing_days), amount_tolerance_minor: tol, fuzzy_threshold: Number(form.fuzzy_threshold) } });
      setMsg({ kind: "success", text: "Organisation settings saved." });
      setF(null); await org.reload(); await refresh();
    } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  return (
    <Card title={`Organisation settings (${o.currency}${o.is_demo ? " · demo" : ""})`}>
      {el}
      <form onSubmit={save} className="grid gap-3 md:grid-cols-2">
        <Field label="Name"><Input required value={form.name} onChange={set("name")} /></Field>
        <Field label="Time zone (IANA)"><Input required value={form.timezone} onChange={set("timezone")} /></Field>
        <Field label="SLA (hours until an exception is overdue)"><Input type="number" min={1} required value={form.sla_hours} onChange={set("sla_hours")} /></Field>
        <Field label={`Maker-checker threshold (${o.currency})`} hint="Write-offs/adjustments at or above this need a different approver than the proposer."><Input required inputMode="decimal" value={form.threshold} onChange={set("threshold")} /></Field>
        <Field label="Matching: date window (days)"><Input type="number" min={0} max={30} value={form.date_window_days} onChange={set("date_window_days")} /></Field>
        <Field label="Matching: timing difference (days)"><Input type="number" min={0} max={60} value={form.timing_days} onChange={set("timing_days")} /></Field>
        <Field label={`Matching: amount tolerance (${o.currency})`}><Input inputMode="decimal" value={form.amount_tolerance} onChange={set("amount_tolerance")} /></Field>
        <Field label="Fuzzy proposal threshold (30–100)"><Input type="number" min={30} max={100} value={form.fuzzy_threshold} onChange={set("fuzzy_threshold")} /></Field>
        <div className="md:col-span-2"><Button type="submit">Save settings</Button><span className="ml-3 text-xs text-slate-500">Current threshold: {fmtMoney(o.maker_checker_threshold_minor, o.currency)}</span></div>
      </form>
    </Card>
  );
}

function UsersTab() {
  const { session } = useAuth();
  const users = useLoad(() => api.get<{ items: User[] }>("/users"), []);
  const { setMsg, el } = useMsg();
  const [nu, setNu] = useState({ email: "", full_name: "", password: "", role: "officer" });
  const [reset, setReset] = useState<User | null>(null);
  const [pw, setPw] = useState("");
  const me = session?.user.id;

  async function create(e: FormEvent) {
    e.preventDefault();
    try { await api.post("/users", nu); setNu({ email: "", full_name: "", password: "", role: "officer" }); setMsg({ kind: "success", text: "User created." }); await users.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  async function patch(u: User, body: Partial<User>, ok: string) {
    try { await api.patch(`/users/${u.id}`, body); setMsg({ kind: "success", text: ok }); await users.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  return (
    <div className="space-y-4">
      {el}
      <Card title="Users">
        {users.error && <ErrorBox error={users.error} onRetry={users.reload} />}
        {users.loading && !users.data ? <Spinner /> : (
          <Table head={["Email", "Name", "Role", "Active", "Last login", ""]}>
            {users.data?.items.map((u) => (
              <tr key={u.id}><Td>{u.email}{u.id === me && <span className="ml-1 text-xs text-slate-500">(you)</span>}</Td><Td>{u.full_name || "—"}</Td>
                <Td><Select aria-label={`Role for ${u.email}`} disabled={u.id === me} value={u.role} onChange={(e) => void patch(u, { role: e.target.value as Role }, "Role updated; the user's sessions were revoked.")} className="w-32">{["admin", "officer", "approver", "auditor"].map((r) => <option key={r}>{r}</option>)}</Select></Td>
                <Td><Badge value={u.is_active ? "active" : "closed"}>{u.is_active ? "active" : "disabled"}</Badge></Td><Td>{fmtDate(u.last_login_at, session?.org.timezone)}</Td>
                <Td><div className="flex gap-1">{u.id !== me && <Button variant="ghost" onClick={() => void patch(u, { is_active: !u.is_active }, u.is_active ? "User disabled." : "User enabled.")}>{u.is_active ? "Disable" : "Enable"}</Button>}<Button variant="ghost" onClick={() => setReset(u)}>Reset password</Button></div></Td></tr>
            ))}
          </Table>
        )}
      </Card>
      <Card title="Add a user">
        <form onSubmit={create} className="grid gap-3 md:grid-cols-5 md:items-end">
          <Field label="Email"><Input type="email" required value={nu.email} onChange={(e) => setNu({ ...nu, email: e.target.value })} /></Field>
          <Field label="Full name"><Input value={nu.full_name} onChange={(e) => setNu({ ...nu, full_name: e.target.value })} /></Field>
          <Field label="Initial password" hint="10+ chars, letters and digits"><Input type="password" required minLength={10} autoComplete="new-password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} /></Field>
          <Field label="Role"><Select value={nu.role} onChange={(e) => setNu({ ...nu, role: e.target.value })}>{["admin", "officer", "approver", "auditor"].map((r) => <option key={r}>{r}</option>)}</Select></Field>
          <Button type="submit">Add user</Button>
        </form>
      </Card>
      {reset && (
        <Modal title={`Reset password for ${reset.email}`} onClose={() => { setReset(null); setPw(""); }}>
          <Field label="New password"><Input type="password" minLength={10} autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
          <p className="mt-2 text-xs text-slate-500">All of the user’s sessions are revoked.</p>
          <div className="mt-4 flex justify-end gap-2"><Button variant="secondary" onClick={() => setReset(null)}>Cancel</Button><Button disabled={pw.length < 10} onClick={async () => { try { await api.post(`/users/${reset.id}/reset-password`, { new_password: pw }); setMsg({ kind: "success", text: "Password reset." }); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); } setReset(null); setPw(""); }}>Reset password</Button></div>
        </Modal>
      )}
    </div>
  );
}

function RulesTab() {
  const data = useLoad(() => api.get<{ aliases: AliasSug[]; ref_rules: RefRuleSug[] }>("/rules/suggestions"), []);
  const { setMsg, el } = useMsg();
  async function act(kind: string, id: number, verb: string) {
    try { await api.post(`/rules/${kind}/${id}/${verb}`); setMsg({ kind: "success", text: `Rule ${verb}d.`.replace("ee", "e") }); await data.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  const btns = (kind: string, id: number, status: string) => (
    <>{status === "suggested" && <><Button variant="ghost" onClick={() => void act(kind, id, "approve")}>Approve</Button><Button variant="ghost" onClick={() => void act(kind, id, "reject")}>Reject</Button></>}{status === "active" && <Button variant="ghost" onClick={() => void act(kind, id, "deactivate")}>Deactivate</Button>}</>
  );
  return (
    <div className="space-y-4">
      {el}
      <Alert kind="info">Suggestions are created from confirmed fuzzy matches and approved manual matches. They have <b>no effect</b> on matching until an administrator or approver activates them.</Alert>
      {data.error && <ErrorBox error={data.error} onRetry={data.reload} />}
      {data.loading && !data.data ? <Spinner /> : (
        <>
          <Card title="Counterparty aliases"><Table head={["Alias (statement)", "Canonical (ledger)", "Status", ""]} empty="No alias suggestions yet.">{data.data?.aliases.map((a) => <tr key={a.id}><Td>{a.alias}</Td><Td>{a.canonical}</Td><Td><Badge value={a.status} /></Td><Td>{btns("alias", a.id, a.status)}</Td></tr>)}</Table></Card>
          <Card title="Reference equivalences"><Table head={["Ledger reference", "Statement reference", "Status", ""]} empty="No reference-rule suggestions yet.">{data.data?.ref_rules.map((r) => <tr key={r.id}><Td>{r.ref_a}</Td><Td>{r.ref_b}</Td><Td><Badge value={r.status} /></Td><Td>{btns("ref_rule", r.id, r.status)}</Td></tr>)}</Table></Card>
        </>
      )}
    </div>
  );
}

function SecretBox({ title, secret, onClose }: { title: string; secret: string; onClose: () => void }) {
  return <Modal title={title} onClose={onClose}><Alert kind="warn">Copy this now. For your security it cannot be shown again.</Alert><code className="block break-all rounded bg-slate-100 p-2 text-sm select-all">{secret}</code><div className="mt-4 flex justify-end"><Button onClick={onClose}>I have saved it</Button></div></Modal>;
}

function KeysTab() {
  const keys = useLoad(() => api.get<{ items: ApiKey[] }>("/api-keys"), []);
  const { setMsg, el } = useMsg();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(["transactions:read"]);
  const [secret, setSecret] = useState("");
  const [revoke, setRevoke] = useState<ApiKey | null>(null);
  async function create(e: FormEvent) {
    e.preventDefault();
    try { const r = await api.post<{ key: string }>("/api-keys", { name, scopes }); setSecret(r.key); setName(""); await keys.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  return (
    <div className="space-y-4">
      {el}
      <Card title="API keys (public API: /api/v1)">
        {keys.error && <ErrorBox error={keys.error} onRetry={keys.reload} />}
        {keys.loading && !keys.data ? <Spinner /> : (
          <Table head={["Name", "Prefix", "Scopes", "Last used", "Status", ""]} empty="No API keys.">
            {keys.data?.items.map((k) => <tr key={k.id}><Td>{k.name}</Td><Td className="font-mono text-xs">{k.prefix}</Td><Td className="max-w-xs text-xs">{k.scopes.join(", ")}</Td><Td>{fmtDate(k.last_used_at)}</Td><Td><Badge value={k.revoked_at ? "dead" : "active"}>{k.revoked_at ? "revoked" : "active"}</Badge></Td><Td>{!k.revoked_at && <Button variant="ghost" onClick={() => setRevoke(k)}>Revoke</Button>}</Td></tr>)}
          </Table>
        )}
      </Card>
      <Card title="Create a key">
        <form onSubmit={create} className="space-y-3">
          <Field label="Name"><Input required value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <fieldset><legend className="mb-1 text-sm font-medium">Scopes (grant the minimum needed)</legend><div className="flex flex-wrap gap-3">{SCOPES.map((s) => <label key={s} className="flex items-center gap-1 text-sm"><input type="checkbox" checked={scopes.includes(s)} onChange={(e) => setScopes(e.target.checked ? [...scopes, s] : scopes.filter((x) => x !== s))} />{s}</label>)}</div></fieldset>
          <Button type="submit" disabled={scopes.length === 0}>Create key</Button>
        </form>
      </Card>
      {secret && <SecretBox title="Your new API key" secret={secret} onClose={() => setSecret("")} />}
      {revoke && <Confirm danger title="Revoke API key?" confirmLabel="Revoke" message={`Requests using ${revoke.prefix}… will fail immediately. This cannot be undone.`} onCancel={() => setRevoke(null)} onConfirm={async () => { try { await api.post(`/api-keys/${revoke.id}/revoke`); setMsg({ kind: "success", text: "Key revoked." }); await keys.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); } setRevoke(null); }} />}
    </div>
  );
}

function HooksTab() {
  const hooks = useLoad(() => api.get<{ items: Webhook[] }>("/webhooks"), []);
  const { setMsg, el } = useMsg();
  const [url, setUrl] = useState("");
  const [events, setEvents] = useState<string[]>([]);
  const [secret, setSecret] = useState("");
  const [view, setView] = useState<Webhook | null>(null);
  const [del, setDel] = useState<Webhook | null>(null);
  async function create(e: FormEvent) {
    e.preventDefault();
    try { const r = await api.post<{ secret: string }>("/webhooks", { url, events }); setSecret(r.secret); setUrl(""); setEvents([]); await hooks.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  return (
    <div className="space-y-4">
      {el}
      <Card title="Webhook endpoints">
        {hooks.error && <ErrorBox error={hooks.error} onRetry={hooks.reload} />}
        {hooks.loading && !hooks.data ? <Spinner /> : (
          <Table head={["URL", "Events", "Active", ""]} empty="No webhooks.">
            {hooks.data?.items.map((h) => <tr key={h.id}><Td className="max-w-xs break-all">{h.url}</Td><Td className="text-xs">{h.events.length ? h.events.join(", ") : "all events"}</Td><Td><Badge value={h.is_active ? "active" : "closed"}>{h.is_active ? "yes" : "paused"}</Badge></Td>
              <Td><div className="flex flex-wrap gap-1"><Button variant="ghost" onClick={() => setView(h)}>Deliveries</Button><Button variant="ghost" onClick={async () => { try { const r = await api.post<{ status: string; last_error: string }>(`/webhooks/${h.id}/test`); setMsg({ kind: r.status === "delivered" ? "success" : "error", text: r.status === "delivered" ? "Test ping delivered." : `Test ping ${r.status}: ${r.last_error}` }); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); } }}>Send test</Button><Button variant="ghost" onClick={async () => { await api.patch(`/webhooks/${h.id}`, { is_active: !h.is_active }); await hooks.reload(); }}>{h.is_active ? "Pause" : "Resume"}</Button><Button variant="ghost" onClick={() => setDel(h)}>Delete</Button></div></Td></tr>)}
          </Table>
        )}
      </Card>
      <Card title="Add an endpoint">
        <form onSubmit={create} className="space-y-3">
          <Field label="HTTPS URL" hint="Private, loopback and link-local destinations are refused (SSRF protection). Payloads are signed with HMAC-SHA256 (header X-Recon-Signature)."><Input type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/webhooks/reconciliation" /></Field>
          <fieldset><legend className="mb-1 text-sm font-medium">Events (none selected = all)</legend><div className="flex flex-wrap gap-3">{EVENTS.map((s) => <label key={s} className="flex items-center gap-1 text-sm"><input type="checkbox" checked={events.includes(s)} onChange={(e) => setEvents(e.target.checked ? [...events, s] : events.filter((x) => x !== s))} />{s}</label>)}</div></fieldset>
          <Button type="submit">Create endpoint</Button>
        </form>
      </Card>
      {secret && <SecretBox title="Signing secret" secret={secret} onClose={() => setSecret("")} />}
      {view && <DeliveriesModal hook={view} onClose={() => setView(null)} />}
      {del && <Confirm danger title="Delete webhook?" confirmLabel="Delete" message={`Stop sending events to ${del.url}?`} onCancel={() => setDel(null)} onConfirm={async () => { try { await api.del(`/webhooks/${del.id}`); await hooks.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); } setDel(null); }} />}
    </div>
  );
}

function DeliveriesModal({ hook, onClose }: { hook: Webhook; onClose: () => void }) {
  const d = useLoad(() => api.get<{ items: WebhookDelivery[] }>(`/webhooks/${hook.id}/deliveries`), []);
  const [msg, setMsg] = useState("");
  return (
    <Modal title={`Deliveries — ${hook.url}`} onClose={onClose} wide>
      {msg && <Alert kind="info" onClose={() => setMsg("")}>{msg}</Alert>}
      {d.loading && !d.data ? <Spinner /> : d.error ? <ErrorBox error={d.error} /> : (
        <Table head={["Event", "Status", "Attempts", "HTTP", "Error", "Next attempt", ""]} empty="No deliveries yet.">
          {d.data?.items.map((x) => <tr key={x.id}><Td>{x.event_type}</Td><Td><Badge value={x.status} /></Td><Td>{x.attempts}</Td><Td>{x.last_status_code ?? "—"}</Td><Td className="max-w-[12rem] truncate text-xs">{x.last_error}</Td><Td>{x.status === "delivered" ? "—" : fmtDate(x.next_attempt_at)}</Td>
            <Td>{x.status !== "delivered" && <Button variant="ghost" onClick={async () => { try { const r = await api.post<{ status: string }>(`/webhooks/deliveries/${x.id}/retry`); setMsg(`Manual retry: ${r.status}`); await d.reload(); } catch (e) { setMsg(errMsg(e)); } }}>Retry now</Button>}</Td></tr>)}
        </Table>
      )}
    </Modal>
  );
}

function DarajaTab() {
  const cfg = useLoad(() => api.get<{ configured: boolean; config: { shortcode: string; source_id: number; enabled: boolean; allowed_ips: string[] } | null }>("/daraja/config"), []);
  const sources = useLoad(() => api.get<{ items: { id: number; name: string; source_type: string }[] }>("/sources"), []);
  const cbs = useLoad(() => api.get<{ items: { id: number; trans_id: string; duplicate_count: number; received_at: string; payload: Record<string, string> }[] }>("/daraja/callbacks"), []);
  const { setMsg, el } = useMsg();
  const [f, setF] = useState({ shortcode: "", source_id: "", ips: "" });
  const [urls, setUrls] = useState<{ validation_url: string; confirmation_url: string } | null>(null);
  const mpesa = sources.data?.items.filter((s) => s.source_type === "mpesa") ?? [];
  async function save(e: FormEvent) {
    e.preventDefault();
    try { const r = await api.post<{ callback_urls: { validation_url: string; confirmation_url: string } }>("/daraja/config", { shortcode: f.shortcode, source_id: Number(f.source_id), allowed_ips: f.ips.split(/[,\s]+/).filter(Boolean) }); setUrls(r.callback_urls); await cfg.reload(); } catch (x) { setMsg({ kind: "error", text: errMsg(x) }); }
  }
  return (
    <div className="space-y-4">
      {el}
      <Card title="Daraja C2B configuration">
        {cfg.data?.config && <p className="mb-3 text-sm">Shortcode <b>{cfg.data.config.shortcode}</b> → source #{cfg.data.config.source_id} · <Badge value={cfg.data.config.enabled ? "active" : "closed"}>{cfg.data.config.enabled ? "enabled" : "disabled"}</Badge> <Button variant="ghost" onClick={async () => { await api.patch("/daraja/config", { enabled: !cfg.data!.config!.enabled }); await cfg.reload(); }}>{cfg.data.config.enabled ? "Disable" : "Enable"}</Button></p>}
        <form onSubmit={save} className="grid gap-3 md:grid-cols-3 md:items-end">
          <Field label="Paybill / till shortcode"><Input required inputMode="numeric" value={f.shortcode} onChange={(e) => setF({ ...f, shortcode: e.target.value })} /></Field>
          <Field label="M-Pesa source"><Select required value={f.source_id} onChange={(e) => setF({ ...f, source_id: e.target.value })}><option value="">Select…</option>{mpesa.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select></Field>
          <Field label="Allowed IPs (optional)"><Input value={f.ips} onChange={(e) => setF({ ...f, ips: e.target.value })} placeholder="comma separated" /></Field>
          <div className="md:col-span-3"><Button type="submit">{cfg.data?.configured ? "Save & rotate callback token" : "Save configuration"}</Button></div>
        </form>
        {mpesa.length === 0 && <p className="mt-2 text-xs text-amber-700">Create a source of type “mpesa” first (Onboarding → standard sources).</p>}
      </Card>
      {urls && <Modal title="Register these URLs in the Daraja portal" onClose={() => setUrls(null)} wide><Alert kind="warn">The secret token inside these URLs is shown once. Rotating the configuration invalidates the previous URLs.</Alert><p className="text-xs font-medium">Validation URL</p><code className="mb-2 block break-all rounded bg-slate-100 p-2 text-xs select-all">{urls.validation_url}</code><p className="text-xs font-medium">Confirmation URL</p><code className="block break-all rounded bg-slate-100 p-2 text-xs select-all">{urls.confirmation_url}</code><div className="mt-4 flex justify-end"><Button onClick={() => setUrls(null)}>I have saved them</Button></div></Modal>}
      <Card title="Recent callbacks" actions={<Button variant="secondary" onClick={() => void cbs.reload()}>Refresh</Button>}>
        <Table head={["Trans ID", "Received", "Duplicates", "Amount", "Sender (masked)"]} empty="No callbacks received yet.">
          {cbs.data?.items.map((c) => <tr key={c.id}><Td className="font-mono text-xs">{c.trans_id}</Td><Td>{fmtDate(c.received_at)}</Td><Td>{c.duplicate_count}</Td><Td>{String(c.payload.amount_minor ?? "")}</Td><Td>{c.payload.msisdn}</Td></tr>)}
        </Table>
      </Card>
    </div>
  );
}
