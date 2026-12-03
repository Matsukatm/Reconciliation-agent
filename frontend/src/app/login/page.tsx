"use client";
import { FormEvent, Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { Alert, Button, Field, Input, errMsg } from "@/components/ui";

function LoginForm() {
  const { login, session, loading } = useAuth();
  const router = useRouter();
  const next = useSearchParams().get("next") || "/";
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!loading && session) router.replace(next.startsWith("/") && !next.startsWith("//") ? next : "/");
  }, [loading, session, router, next]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await login(email.trim(), password);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm" aria-label="Sign in">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Reconciliation Agent</h1>
          <p className="text-sm text-slate-500">Sign in to your organisation</p>
        </div>
        {error && <Alert>{error}</Alert>}
        <Field label="Email"><Input type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        <Field label="Password"><Input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        <Button type="submit" busy={busy} className="w-full">Sign in</Button>
        <p className="text-center text-sm text-slate-500">New organisation? <Link href="/signup" className="text-brand-600 underline">Create an account</Link></p>
      </form>
    </main>
  );
}

export default function LoginPage() {
  return <Suspense fallback={null}><LoginForm /></Suspense>;
}
