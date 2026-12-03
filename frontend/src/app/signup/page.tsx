"use client";
import { FormEvent, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { Alert, Button, Field, Input, Select, errMsg } from "@/components/ui";

export default function SignupPage() {
  const router = useRouter();
  const { login } = useAuth();
  const [f, setF] = useState({ org_name: "", email: "", password: "", currency: "KES", demo: "no" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k: string) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api.post("/onboarding/signup", { org_name: f.org_name, email: f.email, password: f.password, currency: f.currency, demo: f.demo === "yes" });
      await login(f.email, f.password);
      router.replace("/onboarding");
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="w-full max-w-md space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm" aria-label="Create organisation">
        <div><h1 className="text-xl font-semibold text-slate-900">Create your organisation</h1><p className="text-sm text-slate-500">You will be the administrator.</p></div>
        {error && <Alert>{error}</Alert>}
        <Field label="Organisation name"><Input required maxLength={200} value={f.org_name} onChange={set("org_name")} /></Field>
        <Field label="Admin email"><Input type="email" required autoComplete="username" value={f.email} onChange={set("email")} /></Field>
        <Field label="Password" hint="At least 10 characters, with letters and digits."><Input type="password" required minLength={10} autoComplete="new-password" value={f.password} onChange={set("password")} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Base currency"><Input required maxLength={3} value={f.currency} onChange={(e) => setF({ ...f, currency: e.target.value.toUpperCase() })} /></Field>
          <Field label="Start with"><Select value={f.demo} onChange={set("demo")}><option value="no">Empty organisation</option><option value="yes">Demo sandbox (synthetic data)</option></Select></Field>
        </div>
        {f.demo === "yes" && <Alert kind="info">A demo organisation is pre-filled with clearly tagged synthetic data. It is separate from real organisations and can be reset at any time.</Alert>}
        <Button type="submit" busy={busy} className="w-full">Create organisation</Button>
        <p className="text-center text-sm text-slate-500">Already registered? <Link href="/login" className="text-brand-600 underline">Sign in</Link></p>
      </form>
    </main>
  );
}
