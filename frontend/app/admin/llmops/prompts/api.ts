import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";

export async function load<T>(path: string, signal?: AbortSignal): Promise<T> {
  const value = await apiRequest<T>(path, { cache: "no-store", signal }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

export async function send<T>(path: string, method: "POST" | "PATCH", body: unknown): Promise<T> {
  const value = await apiRequest<T>(path, {
    method, cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

export const failText = (cause: unknown) => cause instanceof Error ? cause.message : "요청에 실패했어요.";
