const ZERO_DECIMAL = new Set(["JPY", "UGX", "RWF", "KRW", "VND"]);

/** Format signed integer minor units. Never uses floating point for the integer/fraction split. */
export function fmtMoney(minor: number, currency = "KES"): string {
  const neg = minor < 0;
  const abs = Math.abs(Math.trunc(minor));
  const zero = ZERO_DECIMAL.has(currency.toUpperCase());
  const whole = zero ? abs : Math.floor(abs / 100);
  const frac = zero ? "" : "." + String(abs % 100).padStart(2, "0");
  const grouped = String(whole).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${neg ? "-" : ""}${currency} ${grouped}${frac}`;
}

export function fmtDate(iso?: string | null, tz?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "—";
  return d.toLocaleString("en-GB", { timeZone: tz, year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export function fmtDay(iso?: string | null, tz?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "—";
  return d.toLocaleDateString("en-GB", { timeZone: tz, year: "numeric", month: "short", day: "2-digit" });
}

export function titleCase(s: string): string {
  return s.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

/** Parse a user-entered major-unit amount ("1,234.50") into integer minor units. Returns null if invalid. */
export function parseMinor(input: string, currency = "KES"): number | null {
  const s = input.trim().replace(/,/g, "");
  if (!/^\d+(\.\d{1,2})?$/.test(s)) return null;
  const zero = ZERO_DECIMAL.has(currency.toUpperCase());
  const [w, f = ""] = s.split(".");
  if (zero) return f ? null : parseInt(w, 10);
  return parseInt(w, 10) * 100 + parseInt((f + "00").slice(0, 2), 10);
}
