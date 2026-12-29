import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";

export async function load<T>(path: string, signal?: AbortSignal): Promise<T> {
  const value = await apiRequest<T>(path, { cache: "no-store", signal }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

export async function send<T>(path: string, method: "POST" | "PATCH" | "DELETE", body?: unknown): Promise<T> {
  const value = await apiRequest<T>(path, {
    method, cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}),
  }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

// 연결이 끊기면 fetch 가 TypeError("Failed to fetch")를 낸다.
export const failText = (cause: unknown) => cause instanceof TypeError ? "서버에 연결하지 못했어요."
  : cause instanceof Error ? cause.message : "요청에 실패했어요.";

const KST = "Asia/Seoul";
const numberFormat = new Intl.NumberFormat("ko-KR");
const costFormat = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 4 });
const timeFormat = new Intl.DateTimeFormat("ko-KR", { timeZone: KST, dateStyle: "short", timeStyle: "medium" });
const dayFormat = new Intl.DateTimeFormat("sv-SE", { timeZone: KST });

export const fmtNum = (value: number | null | undefined) => value == null ? "—" : numberFormat.format(value);
// 총괄과 unknown(상위 실행을 찾지 못한 모델 호출)의 1은 모델 호출 1번, 하위 에이전트의 1은 실행 1번이라 숫자에 단위를 붙여 적는다.
export const usageUnit = (agent: string) => agent === "supervisor" || agent === "unknown" ? "모델 호출" : "실행";
export const fmtUsage = (agent: string, count: number) => `${usageUnit(agent)} ${fmtNum(count)}`;
export const fmtCost = (value: number | null | undefined) => value == null ? "—" : `$${costFormat.format(value)}`;
export const fmtMs = (value: number | null | undefined) => value == null ? "—" : value >= 1000 ? `${(value / 1000).toFixed(1)}초` : `${Math.round(value)}ms`;
export function fmtTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : timeFormat.format(date);
}

// 알림 기준값의 화면 단위. 서버는 비율을 0~1, 응답 시간을 ms로 저장·비교한다. 두 번째 값은 화면 1이 저장값으로 얼마인지다.
const ALERT_UNITS: Record<string, [string, number]> = {
  hourly_cost: ["$", 1], p95_latency: ["초", 1000], error_rate: ["%", 0.01], thumbs_down_rate: ["%", 0.01], jev_reject_rate: ["%", 0.01],
};
// 0.07 / 0.01 = 7.000000000000001 같은 부동소수점 꼬리를 자른다.
const trim = (value: number) => Number(value.toPrecision(12));
export const alertUnit = (metric: string) => ALERT_UNITS[metric]?.[0] ?? "";
export const alertStored = (metric: string, shown: number) => trim(shown * (ALERT_UNITS[metric]?.[1] ?? 1));
export const alertShown = (metric: string, stored: number) => trim(stored / (ALERT_UNITS[metric]?.[1] ?? 1));
// 기준값을 조금 넘은 값이 기준값과 같게 보이지 않게 6자리까지 쓴다.
const alertFormat = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 6 });
export const fmtAlert = (metric: string, value: number | null | undefined) => value == null ? "—"
  : metric === "hourly_cost" ? `$${alertFormat.format(value)}` : `${alertFormat.format(alertShown(metric, value))}${alertUnit(metric)}`;

// Date inputs hold KST calendar days; the backend reads date-only values as UTC days, so send explicit +09:00 bounds.
export const kstDay = (ms: number) => dayFormat.format(ms);
export const today = () => kstDay(Date.now());
export const dayLabel = (date: string) => `${+date.slice(5, 7)}/${+date.slice(8, 10)}`;
export const daysAgo = (n: number) => kstDay(Date.now() - n * 86400000);
export const kstRange = (from: string, to: string) => ({ from: `${from}T00:00:00+09:00`, to: `${to}T23:59:59.999+09:00` });

// 서버가 받는 기간: 2020-01-01 이후, 오늘 이하, 시작<=종료, 366일 이내. 날짜 칸은 치는 중에도 0002-12-17 같은 값을 낸다.
const isDay = (value: string) => { const at = Date.parse(value); return !Number.isNaN(at) && new Date(at).toISOString().slice(0, 10) === value; };
// 받지 않는 까닭. 받는 기간이면 "".
export function rangeProblem(from: string, to: string) {
  if (!isDay(from) || !isDay(to)) return "날짜를 모두 입력해 주세요.";
  if (from < "2020-01-01" || to < "2020-01-01") return "2020-01-01부터 고를 수 있어요.";
  if (from > today() || to > today()) return "오늘까지만 고를 수 있어요.";
  if (from > to) return "시작일이 종료일보다 늦어요.";
  return Date.parse(to) - Date.parse(from) < 366 * 86400000 ? "" : "기간은 366일까지예요.";
}
export const validRange = (from: string, to: string) => !rangeProblem(from, to);
// 주소의 기간. 빠진 쪽은 기본값으로 채우고, 서버가 받지 않는 기간이면 기본 7일을 쓴다.
export function readRange(from: string | null, to: string | null) {
  const range = { from: from || daysAgo(6), to: to || today() };
  return validRange(range.from, range.to) ? range : { from: daysAgo(6), to: today() };
}

// Single-key shortcuts must not fire on browser combos, IME composition or while typing/choosing.
export function keyBlocked(event: { ctrlKey: boolean; metaKey: boolean; altKey: boolean; isComposing: boolean; target: unknown }) {
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return true;
  const target = event.target as { tagName?: string; isContentEditable?: boolean } | null;
  return target?.tagName === "INPUT" || target?.tagName === "TEXTAREA" || target?.tagName === "SELECT" || Boolean(target?.isContentEditable);
}

// 주요 단계만: 내부 단계(미들웨어)와 model·tools·하위 LangGraph 껍데기는 빼고 자식을 가장 가까운 보이는 조상으로 올린다. 오류 단계는 남긴다.
export function majorSteps<T extends { name: string; level: string | null; children: T[] }>(nodes: T[], top = true): T[] {
  return nodes.flatMap(node => {
    const children = majorSteps(node.children, false);
    const shell = node.name?.includes("Middleware") || node.name === "model" || node.name === "tools" || (!top && node.name === "LangGraph");
    return shell && String(node.level).toUpperCase() !== "ERROR" ? children : [{ ...node, children }];
  });
}

// user_id는 "member:…"/"guest:…" 해시다. 그 모양이 아니면(원본 번호·이메일일 수 있다) 보이지 않는다.
export function userTag(id: string | null | undefined) {
  const hash = /^(?:member|guest):([0-9a-f]{6})[0-9a-f]*$/.exec(id || "");
  return hash ? `사용자 ${hash[1]}` : "";
}

const ROLES = new Map([["system", "지시문"], ["developer", "지시문"], ["user", "사용자"], ["human", "사용자"], ["assistant", "AI"], ["ai", "AI"], ["tool", "도구"], ["function", "도구"]]);
type RawMessage = { role?: unknown; type?: unknown; content?: unknown; tool_calls?: unknown };
export type Message = { role: string; text: string; calls: { name: string; args: string }[] };

// 입출력이 메시지 목록(Langfuse의 role, LangChain의 type)이면 역할별 글로. 아니면 null(JSON 상자).
export function messagesOf(value: unknown): Message[] | null {
  let data = value;
  if (typeof data === "string") {
    try { data = JSON.parse(data); } catch { return null; }
  }
  const row = data as (RawMessage & { messages?: unknown }) | null;
  const list = (Array.isArray(data) ? data : Array.isArray(row?.messages) ? row.messages : [row]) as (RawMessage | null)[];
  const messages = list.map(item => {
    const role = ROLES.get(String(item?.role ?? item?.type));
    if (!role || item?.content === undefined) return null;
    const content = item.content;
    // Langfuse 콜백은 도구 정의를 {role: "tool", content: {정의}}로 입력 뒤에 붙인다. 실제 도구 결과와 구분한다.
    const definition = role === "도구" && content !== null && typeof content === "object" && !Array.isArray(content);
    const calls = (Array.isArray(item.tool_calls) ? item.tool_calls : []).filter(Boolean) as { name: string; args?: unknown }[];
    return {
      role: definition ? "도구 정의" : role,
      // 글이 아닌 조각(이미지 등)은 종류를 적는다.
      text: Array.isArray(content)
        ? content.map(block => typeof block === "string" ? block : block?.text ?? (block?.type ? `[${block.type}]` : "")).filter(Boolean).join("\n")
        : show(content),
      calls: calls.map(call => ({ name: call.name, args: show(call.args) })),
    };
  });
  return messages.length && messages.every(Boolean) ? messages as Message[] : null;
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
