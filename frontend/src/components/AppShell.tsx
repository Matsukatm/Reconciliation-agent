"use client";
import { ReactNode, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { Spinner } from "@/components/ui";

const NAV: { href: string; label: string; perm: string }[] = [
  { href: "/", label: "Dashboard", perm: "dashboard:read" },
  { href: "/imports", label: "Imports", perm: "imports:read" },
  { href: "/results", label: "Match results", perm: "recon:read" },
  { href: "/exceptions", label: "Exceptions", perm: "exc:read" },
  { href: "/approvals", label: "Approvals", perm: "exc:read" },
  { href: "/checkoffs", label: "Check-offs", perm: "checkoff:read" },
  { href: "/audit", label: "Audit & evidence", perm: "audit:read" },
  { href: "/notifications", label: "Notifications", perm: "notif:read" },
  { href: "/onboarding", label: "Onboarding & demo", perm: "org:read" },
  { href: "/admin", label: "Administration", perm: "users:read" },
];

/** Authentication-aware layout. Hiding nav items is UX only - the backend enforces RBAC on every request. */
export function AppShell({ children }: { children: ReactNode }) {
  const { session, loading, logout, can } = useAuth();
  const router = useRouter();
  const path = usePathname();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!loading && !session) router.replace("/login?next=" + encodeURIComponent(path || "/"));
  }, [loading, session, router, path]);
  useEffect(() => setOpen(false), [path]);

  if (loading || !session) return <Spinner label="Checking your session…" />;
  const items = NAV.filter((n) => can(n.perm));
  const active = (h: string) => (h === "/" ? path === "/" : path === h || path.startsWith(h + "/"));
  const blocked = (() => { const n = NAV.find((x) => active(x.href) && x.href !== "/"); return n ? !can(n.perm) : path === "/" && !can("dashboard:read"); })();

  return (
    <div className="min-h-screen md:flex">
      <header className="sticky top-0 z-30 flex items-center justify-between border-b border-slate-200 bg-white px-4 py-2 md:hidden">
        <button aria-label="Toggle navigation" aria-expanded={open} onClick={() => setOpen(!open)} className="rounded border border-slate-300 px-2 py-1 text-sm">☰ Menu</button>
        <span className="text-sm font-semibold">{session.org.name}</span>
      </header>
      <aside className={`${open ? "block" : "hidden"} w-full shrink-0 border-r border-slate-200 bg-white md:block md:w-60`}>
        <div className="hidden px-4 py-4 md:block"><div className="text-xs uppercase tracking-wide text-slate-400">Reconciliation Agent</div><div className="truncate font-semibold text-slate-900" title={session.org.name}>{session.org.name}</div></div>
        <nav aria-label="Main" className="space-y-0.5 px-2 pb-3">
          {items.map((n) => (
            <Link key={n.href} href={n.href} aria-current={active(n.href) ? "page" : undefined} className={`block rounded-md px-3 py-2 text-sm ${active(n.href) ? "bg-brand-50 font-medium text-brand-700" : "text-slate-600 hover:bg-slate-100"}`}>{n.label}</Link>
          ))}
        </nav>
        <div className="border-t border-slate-100 px-4 py-3 text-xs text-slate-500">
          <div className="truncate" title={session.user.email}>{session.user.email}</div>
          <div className="mb-2 capitalize">Role: {session.user.role}</div>
          <button onClick={() => void logout().then(() => router.replace("/login"))} className="rounded border border-slate-300 px-2 py-1 text-slate-700 hover:bg-slate-50">Sign out</button>
        </div>
      </aside>
      <main className="min-w-0 flex-1">
        {session.org.is_demo && <div role="note" className="border-b border-amber-300 bg-amber-100 px-4 py-2 text-center text-sm font-medium text-amber-900">DEMO SANDBOX — all data here is synthetic. Real organisations are never affected by anything you do in this workspace.</div>}
        <div className="mx-auto max-w-7xl p-4 md:p-6">
          {blocked ? <div role="alert" className="rounded border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">Your role ({session.user.role}) does not have access to this page.</div> : children}
        </div>
      </main>
    </div>
  );
}
