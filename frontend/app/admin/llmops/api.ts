import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";

export async function load<T>(path: string, signal?: AbortSignal): Promise<T> {
  const value = await apiRequest<T>(path, { cache: "no-store", signal }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

export async function send<T>(path: string, method: "POST" | "PATCH", body?: unknown): Promise<T> {
  const value = await apiRequest<T>(path, {
    method, cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}),
  }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

export const failText = (cause: unknown) => cause instanceof Error ? cause.message : "요청에 실패했어요.";

const KST = "Asia/Seoul";
const numberFormat = new Intl.NumberFormat("ko-KR");
const costFormat = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 4 });
const timeFormat = new Intl.DateTimeFormat("ko-KR", { timeZone: KST, dateStyle: "short", timeStyle: "medium" });
const dayFormat = new Intl.DateTimeFormat("sv-SE", { timeZone: KST });

export const fmtNum = (value: number | null | undefined) => value == null ? "—" : numberFormat.format(value);
export const fmtCost = (value: number | null | undefined) => value == null ? "—" : `$${costFormat.format(value)}`;
export const fmtMs = (value: number | null | undefined) => value == null ? "—" : value >= 1000 ? `${(value / 1000).toFixed(1)}초` : `${Math.round(value)}ms`;
export function fmtTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : timeFormat.format(date);
}

// Date inputs hold KST calendar days; the backend reads date-only values as UTC days, so send explicit +09:00 bounds.
export const kstDay = (ms: number) => dayFormat.format(ms);
export const today = () => kstDay(Date.now());
export const dayLabel = (date: string) => `${+date.slice(5, 7)}/${+date.slice(8, 10)}`;
export const daysAgo = (n: number) => kstDay(Date.now() - n * 86400000);
export const kstRange = (from: string, to: string) => ({ from: `${from}T00:00:00+09:00`, to: `${to}T23:59:59.999+09:00` });

// Single-key shortcuts must not fire on browser combos, IME composition or while typing/choosing.
export function keyBlocked(event: { ctrlKey: boolean; metaKey: boolean; altKey: boolean; isComposing: boolean; target: unknown }) {
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return true;
  const target = event.target as { tagName?: string; isContentEditable?: boolean } | null;
  return target?.tagName === "INPUT" || target?.tagName === "TEXTAREA" || target?.tagName === "SELECT" || Boolean(target?.isContentEditable);
}

// Langfuse stores some inputs as JSON strings; show objects pretty-printed (Hangul as is), anything else untouched.
export function show(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value);
      if (parsed && typeof parsed === "object") return JSON.stringify(parsed, null, 2);
    } catch { /* plain text */ }
    return value;
  }
  return JSON.stringify(value, null, 2);
}
