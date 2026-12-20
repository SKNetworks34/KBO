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
export const today = () => new Date().toISOString().slice(0, 10);
export const daysAgo = (n: number) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);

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
