"use client";
import { ReactNode, useCallback, useEffect, useRef, useState, ButtonHTMLAttributes, InputHTMLAttributes, SelectHTMLAttributes, TextareaHTMLAttributes } from "react";
import { ApiError } from "@/lib/api";

export function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return "Something went wrong";
}

/** Loads data with loading/error state and a reload() callback. */
export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setData(await fnRef.current());
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setLoading(false);
    }
  }, []);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, deps);
  return { data, error, loading, reload: load, setData };
}

export function Spinner({ label = "Loading…" }: { label?: string }) {
  return <div role="status" className="flex items-center gap-2 p-6 text-sm text-slate-500"><span className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-brand-500" />{label}</div>;
}

export function Alert({ kind = "error", children, onClose }: { kind?: "error" | "success" | "info" | "warn"; children: ReactNode; onClose?: () => void }) {
  const c = { error: "border-red-200 bg-red-50 text-red-800", success: "border-green-200 bg-green-50 text-green-800", info: "border-blue-200 bg-blue-50 text-blue-800", warn: "border-amber-200 bg-amber-50 text-amber-900" }[kind];
  return <div role={kind === "error" ? "alert" : "status"} className={`mb-3 flex items-start justify-between gap-3 rounded-md border px-3 py-2 text-sm ${c}`}><div>{children}</div>{onClose && <button aria-label="Dismiss" onClick={onClose} className="text-lg leading-none">×</button>}</div>;
}

export function ErrorBox({ error, onRetry }: { error: string; onRetry?: () => void }) {
  return <Alert>{error}{onRetry && <button className="ml-3 underline" onClick={onRetry}>Retry</button>}</Alert>;
}

export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-lg border border-slate-200 bg-white shadow-sm ${className}`}>
      {(title || actions) && <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3"><h2 className="text-sm font-semibold text-slate-800">{title}</h2><div className="flex gap-2">{actions}</div></header>}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return <div className="mb-4 flex flex-wrap items-end justify-between gap-2"><div><h1 className="text-xl font-semibold text-slate-900">{title}</h1>{subtitle && <p className="text-sm text-slate-500">{subtitle}</p>}</div><div className="flex flex-wrap gap-2">{actions}</div></div>;
}

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" | "ghost"; busy?: boolean };
export function Button({ variant = "primary", busy, className = "", children, disabled, ...p }: BtnProps) {
  const v = { primary: "bg-brand-600 text-white hover:bg-brand-700", secondary: "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50", danger: "bg-red-600 text-white hover:bg-red-700", ghost: "text-brand-600 hover:bg-brand-50" }[variant];
  return <button {...p} disabled={disabled || busy} className={`inline-flex items-center justify-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 disabled:cursor-not-allowed disabled:opacity-50 ${v} ${className}`}>{busy && <span className="h-3 w-3 animate-spin rounded-full border-2 border-white/50 border-t-white" />}{children}</button>;
}

const inputCls = "w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-sm focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500";
export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <label className="block text-sm"><span className="mb-1 block font-medium text-slate-700">{label}</span>{children}{hint && <span className="mt-1 block text-xs text-slate-500">{hint}</span>}</label>;
}
export function Input(p: InputHTMLAttributes<HTMLInputElement>) { return <input {...p} className={`${inputCls} ${p.className ?? ""}`} />; }
export function Select(p: SelectHTMLAttributes<HTMLSelectElement>) { return <select {...p} className={`${inputCls} ${p.className ?? ""}`} />; }
export function Textarea(p: TextareaHTMLAttributes<HTMLTextAreaElement>) { return <textarea {...p} className={`${inputCls} ${p.className ?? ""}`} />; }

const badgeColors: Record<string, string> = {
  open: "bg-amber-100 text-amber-800", assigned: "bg-blue-100 text-blue-800", proposed: "bg-purple-100 text-purple-800", approved: "bg-teal-100 text-teal-800",
  posted: "bg-green-100 text-green-800", closed: "bg-slate-200 text-slate-700", matched: "bg-green-100 text-green-800", unmatched: "bg-red-100 text-red-800",
  confirmed: "bg-green-100 text-green-800", rejected: "bg-red-100 text-red-800", invalidated: "bg-slate-200 text-slate-700", resolved: "bg-teal-100 text-teal-800",
  sent: "bg-green-100 text-green-800", failed: "bg-amber-100 text-amber-800", dead: "bg-red-100 text-red-800", pending: "bg-amber-100 text-amber-800",
  delivered: "bg-green-100 text-green-800", exhausted: "bg-red-100 text-red-800", active: "bg-green-100 text-green-800", suggested: "bg-purple-100 text-purple-800",
  completed: "bg-green-100 text-green-800", completed_with_errors: "bg-amber-100 text-amber-800", reconciled: "bg-green-100 text-green-800", short: "bg-red-100 text-red-800",
  over: "bg-amber-100 text-amber-800", unremitted: "bg-red-100 text-red-800", excluded: "bg-slate-200 text-slate-700",
};
export function Badge({ value, children }: { value: string; children?: ReactNode }) {
  return <span className={`inline-block whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${badgeColors[value] ?? "bg-slate-100 text-slate-700"}`}>{children ?? value.replace(/_/g, " ")}</span>;
}

export function Table({ head, children, empty }: { head: string[]; children: ReactNode; empty?: string }) {
  const rows = Array.isArray(children) ? children.length : children ? 1 : 0;
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full text-left text-sm">
        <thead><tr className="border-b border-slate-200 text-xs uppercase tracking-wide text-slate-500">{head.map((h) => <th key={h} className="whitespace-nowrap px-3 py-2 font-medium">{h}</th>)}</tr></thead>
        <tbody className="divide-y divide-slate-100">{children}</tbody>
      </table>
      {rows === 0 && <p className="p-6 text-center text-sm text-slate-500">{empty ?? "Nothing to show."}</p>}
    </div>
  );
}
export const Td = ({ children, className = "" }: { children?: ReactNode; className?: string }) => <td className={`px-3 py-2 align-top ${className}`}>{children}</td>;

export function Pagination({ page, perPage, total, onPage }: { page: number; perPage: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / perPage));
  return (
    <div className="flex items-center justify-between gap-2 pt-3 text-sm text-slate-600">
      <span>{total} total</span>
      <div className="flex items-center gap-2">
        <Button variant="secondary" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</Button>
        <span>Page {page} of {pages}</span>
        <Button variant="secondary" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</Button>
      </div>
    </div>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose]);
  return (
    <div role="dialog" aria-modal="true" aria-label={title} className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 p-0 sm:items-center sm:p-4">
      <div className={`max-h-[90vh] w-full overflow-y-auto rounded-t-xl bg-white p-5 shadow-xl sm:rounded-xl ${wide ? "sm:max-w-3xl" : "sm:max-w-md"}`}>
        <div className="mb-3 flex items-center justify-between"><h2 className="text-base font-semibold">{title}</h2><button aria-label="Close" onClick={onClose} className="text-2xl leading-none text-slate-400 hover:text-slate-700">×</button></div>
        {children}
      </div>
    </div>
  );
}

export function Confirm({ title, message, confirmLabel = "Confirm", danger, onConfirm, onCancel }: { title: string; message: ReactNode; confirmLabel?: string; danger?: boolean; onConfirm: () => void | Promise<void>; onCancel: () => void }) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal title={title} onClose={onCancel}>
      <div className="mb-4 text-sm text-slate-700">{message}</div>
      <div className="flex justify-end gap-2">
        <Button variant="secondary" onClick={onCancel}>Cancel</Button>
        <Button variant={danger ? "danger" : "primary"} busy={busy} onClick={async () => { setBusy(true); try { await onConfirm(); } finally { setBusy(false); } }}>{confirmLabel}</Button>
      </div>
    </Modal>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "good" | "bad" | "warn" }) {
  const t = tone === "bad" ? "text-red-600" : tone === "good" ? "text-green-600" : tone === "warn" ? "text-amber-600" : "text-slate-900";
  return <div className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm"><div className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</div><div className={`mt-1 text-2xl font-semibold ${t}`}>{value}</div>{sub && <div className="mt-1 text-xs text-slate-500">{sub}</div>}</div>;
}

export function BarChart({ data, format = (n: number) => String(n), color = "#2563eb" }: { data: { label: string; value: number }[]; format?: (n: number) => string; color?: string }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  if (data.length === 0 || data.every((d) => d.value === 0)) return <p className="py-6 text-center text-sm text-slate-500">No data yet.</p>;
  return (
    <ul className="space-y-2" aria-label="Bar chart">
      {data.map((d) => (
        <li key={d.label} className="text-xs">
          <div className="mb-0.5 flex justify-between"><span className="text-slate-700">{d.label}</span><span className="font-medium text-slate-900">{format(d.value)}</span></div>
          <div className="h-2.5 w-full rounded bg-slate-100"><div className="h-2.5 rounded" style={{ width: `${(d.value / max) * 100}%`, background: color }} /></div>
        </li>
      ))}
    </ul>
  );
}

export function LineChart({ series, labels }: { series: { name: string; color: string; values: number[] }[]; labels: string[] }) {
  const W = 600, H = 160, P = 24;
  const max = Math.max(1, ...series.flatMap((s) => s.values));
  const x = (i: number) => P + (labels.length <= 1 ? 0 : (i * (W - 2 * P)) / (labels.length - 1));
  const y = (v: number) => H - P - (v / max) * (H - 2 * P);
  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Daily trend chart">
        {[0, 0.5, 1].map((f) => <g key={f}><line x1={P} x2={W - P} y1={y(max * f)} y2={y(max * f)} stroke="#e2e8f0" /><text x={2} y={y(max * f) + 3} fontSize="9" fill="#64748b">{Math.round(max * f)}</text></g>)}
        {series.map((s) => <polyline key={s.name} fill="none" stroke={s.color} strokeWidth="2" points={s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")} />)}
        {labels.map((l, i) => (i % Math.ceil(labels.length / 7) === 0 ? <text key={l} x={x(i)} y={H - 6} fontSize="9" textAnchor="middle" fill="#64748b">{l.slice(5)}</text> : null))}
      </svg>
      <div className="mt-1 flex flex-wrap gap-3 text-xs">{series.map((s) => <span key={s.name} className="flex items-center gap-1"><span className="inline-block h-2 w-3 rounded" style={{ background: s.color }} />{s.name}</span>)}</div>
    </div>
  );
}

export function Tabs({ tabs, active, onChange }: { tabs: { key: string; label: string }[]; active: string; onChange: (k: string) => void }) {
  return <div role="tablist" className="mb-4 flex gap-1 overflow-x-auto border-b border-slate-200">{tabs.map((t) => <button key={t.key} role="tab" aria-selected={active === t.key} onClick={() => onChange(t.key)} className={`whitespace-nowrap px-3 py-2 text-sm font-medium ${active === t.key ? "border-b-2 border-brand-600 text-brand-700" : "text-slate-500 hover:text-slate-800"}`}>{t.label}</button>)}</div>;
}
