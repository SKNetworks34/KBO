"""Langfuse public API proxy for the admin LLMOps screens. Never returns secret keys."""
import ipaddress
import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import httpx

OBS_FIELDS = "core,basic,time,io,metadata,model,usage,prompt,metrics,trace_context"
LIST_FIELDS = "core,basic,time,metadata,model,usage,prompt,trace_context"
ROOT_IO_FIELDS = "core,basic,io"
SPECIALIST_TOOLS = ("ask_web_research", "ask_course", "ask_baseball", "ask_travel_research", "ask_highlight", "ask_place_data")
AGENTS = ("supervisor", *SPECIALIST_TOOLS)
SCORE_FIELDS = "core,details,subject,annotation"
PII_SCORE = "pii_status"  # llm.management.commands.label_pii 가 남긴다: 없음 / 가림 / 확인 필요
PAGE_SIZE = 100
LIST_PAGE = 20
MAX_PAGES = 20  # ponytail: 2000 observations; raise when traces regularly exceed this
IO_LIMIT = 20000
CACHE_HIT_KEYS = ("input_cache_read", "input_cached_tokens", "cache_read_input_tokens", "cache_read")
KST = timezone(timedelta(hours=9))
MIN_DATE = datetime(2020, 1, 1, tzinfo=KST)
MAX_PERIOD = timedelta(days=366)
RECENT_LIMIT = 5  # 에이전트 탭의 최근 대화
TIMEOUT = 10.0
TRACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class LangfuseAdminError(Exception):
    def __init__(self, message, status=502, configured=False):
        super().__init__(message)
        self.status = status
        self.configured = configured or status != 503  # 503 은 대개 Langfuse 미설정이다


def _http_url(value):
    if not isinstance(value, str) or not value:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in " \t\\@" or ch.isspace() for ch in value):
        return False
    parts = urlsplit(value)
    return (
        parts.scheme in ("http", "https")
        and bool(parts.netloc)
        and not parts.username
        and not parts.password
        and not parts.query
        and not parts.fragment
    )


def _private_host(host):
    """Loopback/private IP or an internal single-label name (compose service); never a public hostname."""
    if not host.isascii():
        return False  # httpx normalises fullwidth dots etc. to a different host
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or re.fullmatch(r"[a-z][a-z0-9-]*", host) is not None
    return ip.is_loopback or ip.is_private


def _secure_host(value):
    if not _http_url(value):
        return False
    parts = urlsplit(value)
    return parts.scheme == "https" or _private_host(parts.hostname or "")


def configured():
    host = os.environ.get("LANGFUSE_HOST")
    public = os.environ.get("LANGFUSE_PUBLIC_URL")
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY") and host):
        return False
    if not _secure_host(host):
        return False
    if public and not _http_url(public):
        return False
    return True


def env_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def env_float(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
        if not math.isfinite(value):  # nan/inf 는 상한 비교를 그대로 통과한다
            raise ValueError(name)
    except ValueError as exc:
        raise LangfuseAdminError(f"{name} 값이 올바르지 않습니다.", 400) from exc
    return value


def audit(logger, scope, action, user, result="ok", **fields):
    extra = " ".join(f"{key}={value}" for key, value in fields.items())
    logger.info("%s actor=%s action=%s result=%s %s", scope, getattr(user, "username", "") or getattr(user, "pk", "-"), action, result, extra)


def public_base():
    return (os.environ.get("LANGFUSE_PUBLIC_URL") or "http://localhost:3100").rstrip("/")


def _parse_time(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise LangfuseAdminError("기간 형식이 올바르지 않습니다.", 400) from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def period(params):
    now = datetime.now(timezone.utc)
    start = _parse_time(params.get("from")) if params.get("from") else now - timedelta(days=7)
    end = _parse_time(params.get("to")) if params.get("to") else now
    if params.get("from") and len(str(params.get("from"))) <= 10:
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    if params.get("to") and len(str(params.get("to"))) <= 10:
        end = end.replace(hour=23, minute=59, second=59, microsecond=999000)
    if min(start, end) < MIN_DATE or end - start > MAX_PERIOD:
        raise LangfuseAdminError("조회 기간은 2020-01-01 이후, 366일 이내여야 합니다.", 400)
    return start, end


def _iso(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _offset(params):
    try:
        offset = int(params.get("cursor") or 0)
    except (TypeError, ValueError) as exc:
        raise LangfuseAdminError("cursor가 올바르지 않습니다.", 400) from exc
    if offset < 0:
        raise LangfuseAdminError("cursor가 올바르지 않습니다.", 400)
    return offset


def request(method, path, params=None, json=None, missing=None, error=None):
    error = error or LangfuseAdminError
    if not configured():
        raise error("Langfuse가 설정되지 않았습니다.", 503)
    kw = {"params": params or {}, "auth": (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]), "timeout": TIMEOUT}
    if json is not None:
        kw["json"] = json
    url = os.environ["LANGFUSE_HOST"].rstrip("/") + path
    try:
        response = httpx.request(method, url, **kw)
    except httpx.HTTPError as exc:
        raise error("Langfuse에 연결하지 못했습니다.") from exc
    if response.status_code == 404 and missing:
        raise error(missing, 404)
    if response.status_code >= 400:
        raise error(f"Langfuse HTTP {response.status_code}")
    if not response.content:
        return {}
    try:
        payload = response.json()
    except ValueError as exc:
        raise error("Langfuse 응답을 읽지 못했습니다.") from exc
    if not isinstance(payload, dict):
        raise error("Langfuse 응답 형식이 올바르지 않습니다.")
    return payload


def _get(path, params=None):
    return request("GET", path, params)


def _kst_windows(start, end, days=30):
    """Split [start, end] at KST midnights into pieces of at most `days` days (both ends inclusive)."""
    while (cut := (start.astimezone(KST) + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)) < end:
        yield start, cut - timedelta(milliseconds=1)
        start = cut
    yield start, end


def _metrics(view, metrics, start, end, dimensions=None, filters=None, granularity=None):
    rows = []
    # Hourly rows are capped at 100 by default and row_limit above 1000 is rejected, so long ranges are queried in windows.
    # ponytail: a dimension multiplies rows per hour (assumed <= 8 usage types), hence the shorter windows.
    per_hour, days = (8, 5) if dimensions else (1, 30)
    for since, until in _kst_windows(start, end, days) if granularity else [(start, end)]:
        query = {
            "view": view,
            "metrics": metrics,
            "dimensions": dimensions or [],
            "fromTimestamp": _iso(since),
            "toTimestamp": _iso(until),
        }
        if filters:
            query["filters"] = filters
        if granularity:
            query["timeDimension"] = {"granularity": granularity}
            query["config"] = {"row_limit": min(1000, int((until - since).total_seconds() // 3600) * per_hour + 48)}
        data = _get("/api/public/v2/metrics", {"query": json.dumps(query)}).get("data")
        if not isinstance(data, list):
            raise LangfuseAdminError("Langfuse metrics 응답에 data가 없습니다.")
        rows.extend(data)
    return rows


def _pages(path, params, cursor_key="cursor"):
    rows, truncated, cursor = [], False, None
    for page in range(MAX_PAGES):
        query = dict(params)
        if cursor:
            query[cursor_key] = cursor
        payload = _get(path, query)
        data = payload.get("data")
        if not isinstance(data, list):
            raise LangfuseAdminError("Langfuse 목록 응답에 data가 없습니다.")
        rows.extend(data)
        meta = payload.get("meta") or {}
        cursor = meta.get("cursor")
        if not cursor:
            return rows, truncated
        if page == MAX_PAGES - 1:
            truncated = True
    return rows, truncated


def _paged_offset(path, params):
    rows, truncated, page = [], False, 1
    while page <= MAX_PAGES:
        payload = _get(path, {**params, "page": page, "limit": params.get("limit", PAGE_SIZE)})
        data = payload.get("data")
        if not isinstance(data, list):
            raise LangfuseAdminError("Langfuse 목록 응답에 data가 없습니다.")
        rows.extend(data)
        meta = payload.get("meta") or payload.get("pagination") or {}
        total_pages = meta.get("totalPages") or meta.get("total_pages") or 1
        if page >= total_pages or not data:
            return rows, truncated
        page += 1
    return rows, True


def observations(start, end, extra=None, fields=OBS_FIELDS):
    params = {"limit": PAGE_SIZE, "fields": fields, "fromStartTime": _iso(start), "toStartTime": _iso(end)}
    if extra:
        params.update({k: v for k, v in extra.items() if v is not None and (v != "" or k == "parentObservationId")})
    return _pages("/api/public/v2/observations", params)


def scores(start, end, name=None):
    params = {"limit": PAGE_SIZE, "fields": SCORE_FIELDS, "fromTimestamp": _iso(start), "toTimestamp": _iso(end)}
    return _pages("/api/public/v3/scores", {**params, "name": name} if name else params)


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _cache_hits(usage):
    """호출 1건: CACHE_HIT_KEYS 중 먼저 있는 키 하나가 캐시 읽기 토큰이다."""
    return next((_num(usage[key]) for key in CACHE_HIT_KEYS if key in usage), 0.0)


def _cache_total(sums):
    """여러 호출을 합친 값: 호출마다 키가 다를 수 있어 모두 더한다.
    한 호출은 키를 하나만 적는다(SDK 는 LangChain usage_metadata 의 캐시 읽기를 input_cache_read 로만 옮긴다)."""
    return sum(_num(sums.get(key)) for key in CACHE_HIT_KEYS)


def _usage(row):
    details = row.get("usageDetails") if isinstance(row.get("usageDetails"), dict) else {}
    cache = _cache_hits(details)
    created = _num(details.get("input_cache_creation"))
    if details:
        billed_in = _num(row.get("inputUsage")) or (_num(details.get("input")) + cache + created)
        out = (_num(details.get("output")) + _num(details.get("output_reasoning"))) if (
            "output" in details or "output_reasoning" in details
        ) else _num(row.get("outputUsage"))
        total = _num(details.get("total", row.get("totalUsage"))) or (billed_in + out)
    else:
        billed_in = _num(row.get("inputUsage"))
        out = _num(row.get("outputUsage"))
        total = _num(row.get("totalUsage")) or (billed_in + out)
    details_cost = row.get("costDetails") if isinstance(row.get("costDetails"), dict) else {}
    cost = _num(details_cost.get("total") if details_cost else row.get("totalCost"))
    cost_in = _num(details_cost.get("input")) if details_cost else _num(row.get("inputCost"))
    cost_cache = _num(details_cost.get("input_cache_read")) + _num(details_cost.get("input_cache_creation"))
    cost_out = _num(details_cost.get("output")) if details_cost else _num(row.get("outputCost"))
    cost_reason = _num(details_cost.get("output_reasoning"))
    return {
        "input": billed_in, "output": out, "total": total, "cache": cache, "cost": cost,
        "cost_input": cost_in, "cost_cache": cost_cache, "cost_output": cost_out, "cost_reasoning": cost_reason,
    }


def cache_saving(obs):
    """캐시로 읽고 쓴 토큰을 일반 입력 단가로 냈을 때와의 차이(읽기로 줄어든 금액 - 저장 추가 비용).
    일반 입력 단가는 추적의 입력 비용/토큰에서만 구하고, 구할 수 없는 호출은 세기만 한다."""
    calls, plain = [], defaultdict(lambda: [0.0, 0.0])  # 모델 → [일반 입력 비용, 토큰]
    for row in obs:
        usage, cost = row.get("usageDetails"), row.get("costDetails")
        if str(row.get("type") or "").upper() != "GENERATION" or not isinstance(usage, dict):
            continue
        cost = cost if isinstance(cost, dict) else {}
        model = row.get("model") or row.get("providedModelName")
        tokens, rate = _num(usage.get("input")), None
        if tokens and "input" in cost:
            spent = _num(cost["input"])
            rate = spent / tokens
            plain[model][0] += spent
            plain[model][1] += tokens
        read, write = _cache_hits(usage), _num(usage.get("input_cache_creation"))
        if read or write:
            calls.append((model, read, write, rate, cost))
    saved, priced = 0.0, 0
    for model, read, write, rate, cost in calls:
        if rate is None and model in plain:
            rate = plain[model][0] / plain[model][1]
        if (rate is None or (read and not any(key in cost for key in CACHE_HIT_KEYS))
                or (write and "input_cache_creation" not in cost)):
            continue
        saved += (read + write) * rate - _cache_hits(cost) - _num(cost.get("input_cache_creation"))
        priced += 1
    if not calls:
        return None
    return {"saved": round(saved, 8) if priced else None, "calls": priced, "skipped": len(calls) - priced}


def _ms(start, end):
    if not start or not end:
        return None
    return max(0, int((end - start).total_seconds() * 1000))


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[min(len(ordered), rank) - 1]


def _clip(value):
    if value is None:
        return None, False
    if isinstance(value, str):
        if len(value) > IO_LIMIT:
            try:  # ASCII-escaped JSON would clip as \uXXXX noise and break the frontend parse
                value = json.dumps(json.loads(value), ensure_ascii=False)
            except ValueError:
                pass
        return (value[:IO_LIMIT], True) if len(value) > IO_LIMIT else (value, False)
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= IO_LIMIT:
        return value, False
    return text[:IO_LIMIT], True


def _question_text(raw):
    """단계 input 에서 질문 글을 자르지 않고 꺼낸다."""
    if raw is None:
        return ""
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return raw
    if isinstance(value, dict):
        messages = value.get("messages")
        if isinstance(messages, list) and messages:
            humans = [m for m in messages if isinstance(m, dict) and (m.get("type") == "human" or m.get("role") == "user")]
            current = humans[-1] if humans else messages[-1]
            if isinstance(current, dict) and isinstance(current.get("content"), str):
                return current["content"]
        for key in ("content", "question", "input"):
            if isinstance(value.get(key), str):
                return value[key]
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list) and value:
        return _question_text(value[0])
    return str(value)


def _meta(row):
    return row.get("metadata") if isinstance(row.get("metadata"), dict) else {}


def _allowed(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.lower() in ("true", "1", "yes"):
            return True
        if value.lower() in ("false", "0", "no"):
            return False
    return None


def _project_id(rows):
    for row in rows:
        if row.get("projectId"):
            return row["projectId"]
    return ""


def trace_url(project_id, trace_id):
    base = public_base()
    if project_id and trace_id:
        return f"{base}/project/{quote(str(project_id))}/traces/{quote(str(trace_id))}"
    return f"{base}/trace/{quote(str(trace_id))}" if trace_id else base


def prompt_url(project_id, name):
    base = public_base()
    if project_id and name:
        return f"{base}/project/{quote(str(project_id))}/prompts/{quote(str(name))}"
    return base


def _parse_jsonish(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


_AI_TYPES = {"ai", "assistant", "aimessage"}


def _ai_message(msg):
    msg = _parse_jsonish(msg)
    if not isinstance(msg, dict):
        return None
    kind = msg.get("type") or msg.get("role") or ""
    ident = msg.get("id")
    if not kind and isinstance(ident, (list, tuple)) and ident:
        kind = ident[-1]
    nested = msg.get("data") if isinstance(msg.get("data"), dict) else msg.get("kwargs") if isinstance(msg.get("kwargs"), dict) else {}
    kind = kind or nested.get("type") or nested.get("role") or ""
    return msg if str(kind).lower() in _AI_TYPES else None


def _message_meta(msg):
    msg = _parse_jsonish(msg)
    if not isinstance(msg, dict):
        return {}
    for src in (msg, msg.get("data"), msg.get("kwargs")):
        if isinstance(src, dict) and isinstance(src.get("response_metadata"), dict):
            return src["response_metadata"]
    return {}


def _output_messages(output):
    output = _parse_jsonish(output)
    if isinstance(output, dict):
        messages = output.get("messages")
        return messages if isinstance(messages, list) else [output]
    return output if isinstance(output, list) else []


def _text(content):
    if isinstance(content, list):
        content = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return content if isinstance(content, str) else ""


def final_answer(tree):
    """Last AI message text of the root outputs; else the last GENERATION output text."""
    answer = ""
    for root in tree or []:
        for item in _output_messages(root.get("output")):
            msg = _ai_message(item)
            answer = _text(msg.get("content")) or answer if msg else answer
    if answer:
        return answer
    stack, found = list(reversed(tree or [])), ""
    while stack:
        node = stack.pop()
        if node.get("name") == "jev_decision":
            continue  # JEV classifier output is not the answer
        if str(node.get("type") or "").upper() == "GENERATION":
            out = _parse_jsonish(node.get("output"))
            found = (_text(out.get("content")) if isinstance(out, dict) else out if isinstance(out, str) else "") or found
        stack.extend(reversed(node.get("children") or []))
    return found


def _row_course_direct(row):
    """Live traces keep course_direct on the last AI message response_metadata."""
    if _allowed(_meta(row).get("course_direct")) is True:
        return True
    last = None
    for item in _output_messages(row.get("output")):
        if _ai_message(item):
            last = item
    return last is not None and _allowed(_message_meta(last).get("course_direct")) is True


def _prompt_pair(row):
    prompt = row.get("prompt") if isinstance(row.get("prompt"), dict) else {}
    name = row.get("promptName") or prompt.get("name") or ""
    version = row.get("promptVersion") if row.get("promptVersion") is not None else prompt.get("version")
    return name, version


def _by_id(rows):
    return {row.get("id"): row for row in rows if row.get("id")}


def _ancestors(row, index):
    seen, current = set(), row
    while current:
        yield current
        parent = current.get("parentObservationId")
        if not parent or parent in seen:
            return
        seen.add(parent)
        current = index.get(parent)


def _specialist_span(row, index):
    """이 관측을 감싼(자신 포함) 가장 가까운 하위 에이전트 실행. 없으면 총괄의 일이다."""
    return next((item for item in _ancestors(row, index) if item.get("name") in SPECIALIST_TOOLS), None)


def _owner(row):
    """ask_* 실행 밖으로 보이는 관측의 주인. 하위 에이전트 안의 관측은 parent_id 메타데이터를 갖는데(sub_agents._delegate),
    실행이 안 보이면 조회 범위 밖이므로 총괄로 돌리지 않는다."""
    return "unknown" if _meta(row).get("parent_id") else "supervisor"


def _agent_call(row, index):
    """이 관측이 어떤 에이전트의 호출 1번이면 그 이름. 총괄은 모델 호출, 하위 에이전트는 실행(ask_*) 단위다."""
    kind = (row.get("type") or "").upper()
    if kind == "TOOL" and row.get("name") in SPECIALIST_TOOLS:
        return row["name"]
    return _owner(row) if kind == "GENERATION" and not _specialist_span(row, index) else None


def _score_trace(score):
    subject = score.get("subject") if isinstance(score.get("subject"), dict) else {}
    return subject.get("id") or score.get("traceId")


def _feedback_map(score_rows):
    mapped = {}
    for score in score_rows:
        if score.get("name") != "user_feedback":
            continue
        tid = _score_trace(score)
        if not tid:
            continue
        value = score.get("value")
        mapped[tid] = "up" if _num(value) >= 1 else "down"
    return mapped


def _pii_map(score_rows):
    return {_score_trace(s): s.get("value") for s in score_rows if s.get("name") == PII_SCORE and _score_trace(s)}


def _messages(value):
    """LangGraph 입력에서 사람·AI 글만 [{role, content}] 로."""
    data = _parse_jsonish(value)
    rows = data.get("messages") if isinstance(data, dict) else None
    out = []
    for msg in rows if isinstance(rows, list) else []:
        if not isinstance(msg, dict):
            continue
        kind = str(msg.get("type") or msg.get("role") or "").lower()
        role = "human" if kind in ("human", "user") else "ai" if kind in _AI_TYPES else None
        text = _text(msg.get("content")).strip()
        if role and text:
            out.append({"role": role, "content": text})
    return out


def _tree(nodes):
    """parent_id 로 부모·자식을 잇고 시작 시각 순으로 정렬한 최상위 목록."""
    by_id = {node["id"]: node for node in nodes if node.get("id")}
    roots = []
    for node in by_id.values():
        parent = by_id.get(node["parent_id"])
        if parent and parent is not node:
            parent["children"].append(node)
        else:
            roots.append(node)

    def sort(items):
        items.sort(key=lambda n: n.get("start_time") or "")
        for child in items:
            sort(child["children"])

    sort(roots)
    return roots


def _graphs(rows):
    """LangGraph 단계를 최상위 먼저, 그다음 이른 순으로. 하위 에이전트의 입력은 지시문이라 질문은 앞의 것에서 읽는다."""
    return sorted((r for r in rows if r.get("name") == "LangGraph"),
                  key=lambda r: (bool(r.get("parentObservationId")), r.get("startTime") or ""))


def conversation(trace_id):
    """개인정보 판정·데이터셋용: 질문 전문, 앞 대화(HISTORY_WINDOW 개), 답변, 분류 모델 판정."""
    if not isinstance(trace_id, str) or not TRACE_ID.match(trace_id):
        raise LangfuseAdminError("trace_id가 올바르지 않습니다.", 400)
    rows, _ = _pages("/api/public/v2/observations", {"limit": PAGE_SIZE, "fields": OBS_FIELDS, "traceId": trace_id})
    if not rows:
        raise LangfuseAdminError("해당 대화를 찾지 못했습니다.", 404)
    from llm.v2.middleware.jev_guidelines import HISTORY_WINDOW
    graphs = _graphs(rows)
    messages = _messages(graphs[0].get("input")) if graphs else []
    asked = next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "human"), None)
    summary = group_traces(rows)[0]
    tree = _tree([{**r, "parent_id": r.get("parentObservationId"), "start_time": r.get("startTime"), "children": []}
                  for r in rows])
    return {
        "question": "" if asked is None else messages[asked]["content"],
        "history": [] if asked is None else messages[:asked][-HISTORY_WINDOW:],
        "answer": final_answer(tree),
        "jev_allowed": summary["jev_allowed"], "capabilities": summary["capabilities"],
        "course_request": summary["course_request"],
    }


def group_traces(rows, feedback=None, full_questions=None):
    """행의 question 은 앞 120자다. full_questions(dict)를 주면 검색용 전문을 trace_id 별로 따로 담는다."""
    grouped = defaultdict(list)
    for row in rows:
        tid = row.get("traceId")
        if tid:
            grouped[tid].append(row)
    traces = []
    for tid, items in grouped.items():
        starts = [_parse_time(r.get("startTime")) for r in items if r.get("startTime")]
        ends = [_parse_time(r.get("endTime") or r.get("startTime")) for r in items if r.get("startTime")]
        start, end = (min(starts) if starts else None), (max(ends) if ends else None)
        usage = {"input": 0.0, "output": 0.0, "total": 0.0, "cache": 0.0, "cost": 0.0,
                 "cost_input": 0.0, "cost_cache": 0.0, "cost_output": 0.0, "cost_reasoning": 0.0}
        models, error, jev = [], False, None
        capabilities, prompts, course_direct, course_request = [], [], False, None
        index, agents = _by_id(items), []
        for row in items:
            if (agent := _agent_call(row, index)) and agent not in agents:
                agents.append(agent)
            if (row.get("type") or "").upper() == "GENERATION" or row.get("usageDetails"):
                part = _usage(row)
                for key in usage:
                    usage[key] += part[key]
            if row.get("model") and row["model"] not in models:
                models.append(row["model"])
            if str(row.get("level") or "").upper() == "ERROR":
                error = True
            if row.get("name") == "jev_decision":
                jev = _allowed(_meta(row).get("allowed"))
                raw_caps = _meta(row).get("capabilities") or []
                if isinstance(raw_caps, str):
                    raw_caps = [raw_caps]
                capabilities = [str(cap) for cap in raw_caps if cap]
                course_request = _meta(row).get("course_request") or course_request
            name, version = _prompt_pair(row)
            if name:
                prompts.append({"name": name, "version": version})
            if _row_course_direct(row):
                course_direct = True
        graphs = _graphs(items)
        question = _question_text(graphs[0].get("input")) if graphs else ""
        if not question:
            roots = [r for r in items if not r.get("parentObservationId")]
            for row in roots + items:
                question = _question_text(row.get("input"))
                if question:
                    break
        if full_questions is not None:
            full_questions[tid] = question
        traces.append({
            "trace_id": tid,
            "start_time": items[0].get("startTime") if not start else _iso(start),
            "question": question[:120],
            "latency_ms": _ms(start, end),
            "tokens": int(usage["total"]),
            "input_tokens": int(usage["input"]),
            "output_tokens": int(usage["output"]),
            "cost": round(usage["cost"], 8),
            "cost_input": round(usage["cost_input"], 8),
            "cost_cache": round(usage["cost_cache"], 8),
            "cost_output": round(usage["cost_output"], 8),
            "cost_reasoning": round(usage["cost_reasoning"], 8),
            "cache_tokens": int(usage["cache"]),
            "models": models,
            "jev_allowed": jev,
            "capabilities": capabilities,
            "agents": agents,
            "prompts": prompts,
            "course_direct": course_direct,
            "course_request": course_request,
            "error": error,
            "feedback": (feedback or {}).get(tid),
            "user_id": next((r.get("userId") for r in items if r.get("userId")), None),
            "session_id": next((r.get("sessionId") for r in items if r.get("sessionId")), None),
            "level": "ERROR" if error else ("WARNING" if any(str(r.get("level") or "").upper() == "WARNING" for r in items) else "DEFAULT"),
            "project_id": _project_id(items),
            "langfuse_url": trace_url(_project_id(items), tid),
        })
    traces.sort(key=lambda row: row.get("start_time") or "", reverse=True)
    return traces


def _queue_pending():
    queues, truncated = _paged_offset("/api/public/annotation-queues", {"limit": PAGE_SIZE})
    pending = 0
    for queue in queues:
        qid = queue.get("id")
        if not qid:
            continue
        items, cut = _paged_offset(f"/api/public/annotation-queues/{qid}/items", {"limit": PAGE_SIZE, "status": "PENDING"})
        pending += sum(1 for item in items if str(item.get("status") or "").upper() == "PENDING")
        if cut:
            truncated = True
            break
    return pending, truncated


def _attach_root_io(rows, start, end, extra=None):
    roots, truncated = observations(start, end, {**(extra or {}), "parentObservationId": ""}, fields=ROOT_IO_FIELDS)
    by_id = {row.get("id"): row for row in rows if row.get("id")}
    for root in roots:
        target = by_id.get(root.get("id"))
        if target is not None:
            target["input"] = root.get("input")
            if root.get("output") is not None:
                target["output"] = root.get("output")
    return truncated


def _series(start, end, traces):
    """Hourly (<=2 days) or daily (KST) buckets from hourly Langfuse metrics; p95 from traces."""
    daily = end - start > timedelta(days=2)

    def bucket(value):
        local = _parse_time(value).astimezone(KST)
        local = local.replace(minute=0, second=0, microsecond=0)
        return (local.replace(hour=0) if daily else local).isoformat()

    points = {}

    def point(key):
        return points.setdefault(key, {"t": key, "traces": 0, "cost": 0.0, "tokens": 0, "errors": 0, "lat": [],
                                       "input": 0.0, "usage": defaultdict(float)})

    base = _metrics("observations", [
        {"measure": "traceId", "aggregation": "uniq"},
        {"measure": "totalTokens", "aggregation": "sum"},
        {"measure": "totalCost", "aggregation": "sum"},
        {"measure": "inputTokens", "aggregation": "sum"},
    ], start, end, granularity="hour")
    for item in base:
        if item.get("time_dimension"):
            p = point(bucket(item["time_dimension"]))
            p["traces"] += int(_num(item.get("uniq_traceId")))  # ponytail: a trace spanning an hour edge counts in both
            p["tokens"] += int(_num(item.get("sum_totalTokens")))
            p["cost"] += _num(item.get("sum_totalCost"))
            p["input"] += _num(item.get("sum_inputTokens"))
    for item in _metrics("observations", [{"measure": "usageByType", "aggregation": "sum"}], start, end,
                         dimensions=[{"field": "usageType"}], granularity="hour"):
        if item.get("time_dimension") and item.get("usageType"):
            point(bucket(item["time_dimension"]))["usage"][item["usageType"]] += _num(item.get("sum_usageByType"))
    errs = _metrics("observations", [{"measure": "count", "aggregation": "count"}], start, end, filters=[
        {"column": "level", "operator": "=", "value": "ERROR", "type": "string"},
    ], granularity="hour")
    for item in errs:
        if item.get("time_dimension"):
            point(bucket(item["time_dimension"]))["errors"] += int(_num(item.get("count_count")))
    for t in traces:
        if t.get("start_time") and t.get("latency_ms") is not None and (key := bucket(t["start_time"])) in points:
            points[key]["lat"].append(t["latency_ms"])
    out = []
    for key in sorted(points):
        p = points[key]
        # 비율은 구간 토큰 합으로 계산한다(시간별 비율을 평균 내지 않는다).
        row = {"t": key, "traces": p["traces"], "cost": round(p["cost"], 8), "tokens": p["tokens"], "errors": p["errors"],
               "cache_ratio": round(_cache_total(p["usage"]) / p["input"], 4) if p["input"] else None}
        if p["lat"]:
            row["p95_latency_ms"] = _percentile(p["lat"], 95)
        out.append(row)
    return out


def overview(params):
    start, end = period(params)
    totals = _metrics("observations", [
        {"measure": "count", "aggregation": "count"},
        {"measure": "traceId", "aggregation": "uniq"},
        {"measure": "inputTokens", "aggregation": "sum"},
        {"measure": "outputTokens", "aggregation": "sum"},
        {"measure": "totalTokens", "aggregation": "sum"},
        {"measure": "totalCost", "aggregation": "sum"},
    ], start, end)
    row = totals[0] if totals else {}
    generations = _metrics("observations", [{"measure": "count", "aggregation": "count"}], start, end, filters=[
        {"column": "type", "operator": "=", "value": "GENERATION", "type": "string"},
    ])
    # 오류 링크의 목록(error=true)처럼 오류 단계가 있는 대화를 센다.
    errors = _metrics("observations", [{"measure": "traceId", "aggregation": "uniq"}], start, end, filters=[
        {"column": "level", "operator": "=", "value": "ERROR", "type": "string"},
    ])
    usage_types = _metrics("observations", [{"measure": "usageByType", "aggregation": "sum"}], start, end, dimensions=[{"field": "usageType"}])
    models = _metrics("observations", [
        {"measure": "totalCost", "aggregation": "sum"},
        {"measure": "totalTokens", "aggregation": "sum"},
        {"measure": "count", "aggregation": "count"},
    ], start, end, dimensions=[{"field": "providedModelName"}])
    thumbs = _metrics("scores-numeric", [
        {"measure": "count", "aggregation": "count"},
        {"measure": "value", "aggregation": "sum"},
    ], start, end, dimensions=[{"field": "name"}], filters=[
        {"column": "name", "operator": "=", "value": "user_feedback", "type": "string"},
    ])
    usage_map = {item.get("usageType"): _num(item.get("sum_usageByType")) for item in usage_types}
    cache_tokens = _cache_total(usage_map)
    input_tokens = _num(row.get("sum_inputTokens"))
    obs, truncated = observations(start, end, fields=LIST_FIELDS)
    truncated = _attach_root_io(obs, start, end) or truncated
    traces = group_traces(obs)
    latencies = [t["latency_ms"] for t in traces if t.get("latency_ms") is not None]
    jev_rows = [t for t in traces if t.get("jev_allowed") is not None]
    rejected = sum(1 for t in jev_rows if t["jev_allowed"] is False)
    caps = defaultdict(lambda: {"calls": 0, "rejected": 0})
    for item in obs:
        if item.get("name") != "jev_decision":
            continue
        capabilities = _meta(item).get("capabilities") or []
        if isinstance(capabilities, str):
            capabilities = [capabilities]
        names = [str(cap) for cap in capabilities if cap] or ["(없음)"]
        allowed = _allowed(_meta(item).get("allowed"))
        for cap in names:
            caps[cap]["calls"] += 1
            if allowed is False:
                caps[cap]["rejected"] += 1
    score_row = next((item for item in thumbs if item.get("name") == "user_feedback"), thumbs[0] if thumbs else {})
    up = int(_num(score_row.get("sum_value")))
    total_fb = int(_num(score_row.get("count_count")))
    project_id = _project_id(obs)
    pending, queue_trunc = _queue_pending()
    return {
        "configured": True,
        "from": _iso(start),
        "to": _iso(end),
        "traces": int(_num(row.get("uniq_traceId"))) or len(traces),
        "llm_calls": int(_num((generations[0] if generations else {}).get("count_count"))),
        "input_tokens": int(input_tokens),
        "output_tokens": int(_num(row.get("sum_outputTokens"))),
        "total_tokens": int(_num(row.get("sum_totalTokens"))),
        "cache_tokens": int(cache_tokens),
        "cache_creation_tokens": int(usage_map.get("input_cache_creation") or 0),
        "cache_ratio": round(cache_tokens / input_tokens, 4) if input_tokens else None,
        "cache_saving": cache_saving(obs),
        "cost": round(_num(row.get("sum_totalCost")), 8),
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p95_ms": _percentile(latencies, 95),
        "errors": int(_num((errors[0] if errors else {}).get("uniq_traceId"))),
        "models": [
            {"model": item.get("providedModelName") or "(없음)", "cost": round(_num(item.get("sum_totalCost")), 8),
             "tokens": int(_num(item.get("sum_totalTokens"))), "calls": int(_num(item.get("count_count")))}
            for item in models if item.get("providedModelName")
        ],
        "jev_total": len(jev_rows),
        "jev_rejected": rejected,
        "jev_reject_rate": round(rejected / len(jev_rows), 4) if jev_rows else None,
        "jev_capabilities": [
            {"name": name, "calls": st["calls"], "rejected": st["rejected"]}
            for name, st in sorted(caps.items(), key=lambda kv: (-kv[1]["calls"], kv[0]))
        ],
        "series": _series(start, end, traces),
        "agents": _agent_rows(obs),
        "tools": _tool_rows(obs),
        "course_paths": _course_paths(traces, obs),
        "thumbs_up": up,
        "thumbs_down": max(0, total_fb - up),
        "review_queue_pending": pending,
        "review_queue_truncated": queue_trunc,
        "truncated": truncated or queue_trunc,
        "project_id": project_id,
        "langfuse_url": public_base() if not project_id else f"{public_base()}/project/{quote(str(project_id))}",
    }


def _span_stats():
    return {"calls": 0, "cost": 0.0, "latency": []}


def _add_span(bucket, row, cost=None):
    bucket["calls"] += 1
    bucket["cost"] += _usage(row)["cost"] if cost is None else cost
    start, end = _parse_time(row.get("startTime")), _parse_time(row.get("endTime") or row.get("startTime"))
    latency = _ms(start, end)
    if latency is not None:
        bucket["latency"].append(latency)


def _stat_row(name, bucket):
    lat = bucket["latency"]
    return {
        "name": name,
        "calls": bucket["calls"],
        "cost": round(bucket["cost"], 8),
        "p50_latency_ms": _percentile(lat, 50),
        "p95_latency_ms": _percentile(lat, 95),
    }


def _kst_day(row):
    started = _parse_time(row.get("startTime"))
    return started.astimezone(KST).date().isoformat() if started else None


def _busy_ms(spans):
    """겹쳐 돈 시간은 한 번만 센 걸린 시간."""
    total, until = 0, None
    for start, end in sorted(spans):
        total += _ms(max(start, until or start), end)  # 앞 실행 안에서 끝났으면 0
        until = max(end, until or end)
    return total


def _agent_rows(obs, traces=None):
    """에이전트별 호출·응답 시간·비용·오류율·캐시 적중률. 호출 단위는 _agent_call 을 따른다.
    개요는 쓰인 에이전트만. traces(group_traces 결과, 최근 순)를 주면(에이전트 탭) 안 쓰인 것까지
    모두 돌려주고 쓴 도구·KST 날짜별 호출·비용·최근 대화를 더한다."""
    index = _by_id(obs)
    buckets = {name: {**_span_stats(), "errors": set(), "input": 0.0, "cache": 0.0, "tools": Counter(),
                      "days": defaultdict(lambda: [0, 0.0]), "spans": defaultdict(list), "failed": set()}
               for name in (*AGENTS, "unknown")}
    for row in obs:
        kind = (row.get("type") or "").upper()
        span = _specialist_span(row, index)
        owner = buckets[span["name"] if span else _owner(row)]
        day = _kst_day(span or row)  # 하위 에이전트의 비용은 그 실행이 시작한 날에 센다
        call = _agent_call(row, index)
        if call:
            _add_span(buckets[call], row, cost=0.0 if kind == "TOOL" else None)
            if day:
                owner["days"][day][0] += 1
            spans = owner["spans"][row.get("traceId")]
            if started := _parse_time(row.get("startTime")):
                spans.append((started, _parse_time(row.get("endTime")) or started))
        if kind == "GENERATION":
            usage = _usage(row)
            if span:  # 총괄 비용은 _add_span 이 이미 더했다
                owner["cost"] += usage["cost"]
            if day:
                owner["days"][day][1] += usage["cost"]
            owner["input"] += usage["input"]
            owner["cache"] += usage["cache"]
        elif kind == "TOOL" and row.get("name") not in SPECIALIST_TOOLS:
            owner["tools"][row.get("name") or "(없음)"] += 1
        # 하위 에이전트는 안에서 난 오류를 실행 1번에 한 번만 센다. 총괄은 실패한 모델 호출만 센다.
        if str(row.get("level") or "").upper() == "ERROR" and (span or call):
            owner["errors"].add((span or row).get("id"))
            owner["failed"].add(row.get("traceId"))
    rows = []
    for name, bucket in buckets.items():
        calls = bucket["calls"]
        if not calls and (traces is None or name == "unknown"):
            continue
        item = {
            **_stat_row(name, bucket),
            "error_rate": round(len(bucket["errors"]) / calls, 4) if calls else None,
            "cache_ratio": round(bucket["cache"] / bucket["input"], 4) if bucket["input"] else None,
        }
        if traces is not None:
            item["tools"] = [{"name": tool, "calls": count} for tool, count in
                             sorted(bucket["tools"].items(), key=lambda pair: (-pair[1], pair[0]))]
            item["days"] = [{"date": date, "calls": count, "cost": round(cost, 8)}
                            for date, (count, cost) in sorted(bucket["days"].items())]
            item["recent"] = [{
                "trace_id": trace["trace_id"], "question": trace["question"], "start_time": trace["start_time"],
                "latency_ms": _busy_ms(bucket["spans"][trace["trace_id"]]), "error": trace["trace_id"] in bucket["failed"],
            } for trace in [t for t in traces if t["trace_id"] in bucket["spans"]][:RECENT_LIMIT]]
        rows.append(item)
    return rows


def _tool_rows(obs):
    index = _by_id(obs)
    children = defaultdict(list)
    for row in obs:
        parent = row.get("parentObservationId")
        if parent:
            children[parent].append(row)
    buckets = defaultdict(_span_stats)
    for row in obs:
        if (row.get("type") or "").upper() != "TOOL":
            continue
        name = row.get("name") or "(없음)"
        cost = 0.0
        stack = list(children.get(row.get("id"), []))
        seen = set()
        while stack:
            child = stack.pop()
            cid = child.get("id")
            if cid in seen:
                continue
            seen.add(cid)
            if (child.get("type") or "").upper() == "GENERATION":
                cost += _usage(child)["cost"]
            stack.extend(children.get(cid, []))
        _add_span(buckets[name], row, cost=cost)
    return [_stat_row(name, buckets[name]) for name in sorted(buckets, key=lambda n: (-buckets[n]["calls"], n))]


def _course_paths(traces, obs):
    course_ids = {row.get("traceId") for row in obs if row.get("name") == "ask_course"}
    direct, general = [], []
    for trace in traces:
        latency = trace.get("latency_ms")
        if latency is None:
            continue
        request = str(trace.get("course_request") or "").upper()
        involved = trace.get("course_direct") or trace["trace_id"] in course_ids or request in ("NEW", "EDIT")
        if not involved:
            continue
        (direct if trace.get("course_direct") else general).append(latency)
    def pack(values):
        return {
            "count": len(values),
            "p50_ms": _percentile(values, 50),
            "p95_ms": _percentile(values, 95),
        }
    return {"direct": pack(direct), "general": pack(general)}


def _trace_ids(params):
    raw = params.get("trace_ids") or ""
    ids = [part.strip() for part in str(raw).split(",") if part.strip()]
    for item in ids:
        if not TRACE_ID.match(item):
            raise LangfuseAdminError("trace_ids가 올바르지 않습니다.", 400)
    return set(ids)


def _min_latency(params):
    raw = params.get("min_latency")
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise LangfuseAdminError("min_latency가 올바르지 않습니다.", 400) from exc
    if value < 0:
        raise LangfuseAdminError("min_latency가 올바르지 않습니다.", 400)
    return value


def _matches(trace, params, skip=None, full_questions=None):
    skip = skip or set()
    if "level" not in skip:
        level = (params.get("level") or "").upper()
        error = params.get("error")
        if level and not (trace.get("level") == level or (level == "ERROR" and trace.get("error"))):
            return False
        if error not in (None, "") and "error" not in skip:
            wanted = _allowed(error)
            if wanted is None and str(error).lower() in ("1", "true", "error"):
                wanted = True
            if wanted is True and not trace.get("error"):
                return False
            if wanted is False and trace.get("error"):
                return False
    if "jev_allowed" not in skip and params.get("jev_allowed") not in (None, ""):
        if trace.get("jev_allowed") is not _allowed(params.get("jev_allowed")):
            return False
    if "capability" not in skip and params.get("capability"):
        caps = trace.get("capabilities") or []
        wanted = params.get("capability")
        if wanted == "(없음)":
            if caps:
                return False
        elif wanted not in caps:
            return False
    if "model" not in skip and params.get("model"):
        models = trace.get("models") or []
        wanted = params.get("model")
        if wanted == "(없음)":
            if models:
                return False
        elif wanted not in models:
            return False
    if "min_latency" not in skip:
        minimum = _min_latency(params)
        if minimum is not None and (trace.get("latency_ms") is None or trace["latency_ms"] < minimum):
            return False
    if "feedback" not in skip and params.get("feedback"):
        wanted = str(params.get("feedback")).lower()
        if wanted in ("down", "thumbs_down", "0") and trace.get("feedback") != "down":
            return False
        if wanted in ("up", "thumbs_up", "1") and trace.get("feedback") != "up":
            return False
    if "prompt" not in skip and params.get("prompt"):
        names = [item.get("name") for item in trace.get("prompts") or []]
        if params.get("prompt") not in names:
            return False
    if "version" not in skip and params.get("version") not in (None, ""):
        versions = [str(item.get("version")) for item in trace.get("prompts") or [] if item.get("version") is not None]
        if str(params.get("version")) not in versions:
            return False
        if params.get("prompt") and not any(
            item.get("name") == params.get("prompt") and str(item.get("version")) == str(params.get("version"))
            for item in trace.get("prompts") or []
        ):
            return False
    if "agent" not in skip and params.get("agent"):
        agents = trace.get("agents") or []
        wanted = params.get("agent")
        if wanted == "(없음)":
            if agents:
                return False
        elif wanted not in agents:
            return False
    if "trace_ids" not in skip:
        wanted_ids = _trace_ids(params)
        if wanted_ids and trace.get("trace_id") not in wanted_ids:
            return False
    needle = (params.get("q") or "").strip().casefold()
    question = (full_questions or {}).get(trace.get("trace_id")) or trace.get("question") or ""
    if needle and needle not in question.casefold():
        return False
    return True


def _count_map(values):
    counts = defaultdict(int)
    for value in values:
        if value in (None, ""):
            counts["(없음)"] += 1
        else:
            counts[str(value)] += 1
    return [{"value": key, "count": counts[key]} for key in sorted(counts, key=lambda item: (-counts[item], item))]


def _facets(traces, params, full_questions=None):
    def subset(skip):
        return [trace for trace in traces if _matches(trace, params, skip, full_questions)]
    jev = subset({"jev_allowed"})
    caps = subset({"capability"})
    models = subset({"model"})
    errors = subset({"level", "error"})
    feedback = subset({"feedback"})
    prompts = subset({"prompt", "version"})
    agent_values = [name for trace in subset({"agent"}) for name in trace.get("agents") or ["(없음)"]]
    cap_values, model_values, prompt_values = [], [], []
    for trace in caps:
        cap_values.extend(trace.get("capabilities") or ["(없음)"])
    for trace in models:
        model_values.extend(trace.get("models") or ["(없음)"])
    for trace in prompts:
        names = [item.get("name") for item in trace.get("prompts") or [] if item.get("name")]
        prompt_values.extend(names or ["(없음)"])
    return {
        "jev_allowed": _count_map([
            "true" if t.get("jev_allowed") is True else "false" if t.get("jev_allowed") is False else None for t in jev
        ]),
        "capability": _count_map(cap_values),
        "model": _count_map(model_values),
        "error": _count_map(["true" if t.get("error") else "false" for t in errors]),
        "feedback": _count_map([t.get("feedback") for t in feedback]),
        "prompt": _count_map(prompt_values),
        "agent": _count_map(agent_values),
    }


def list_traces(params):
    start, end = period(params)
    extra = {}
    if params.get("user"):
        extra["userId"] = params.get("user")
    if params.get("session"):
        extra["sessionId"] = params.get("session")
    _min_latency(params)
    _trace_ids(params)
    obs, truncated = observations(start, end, extra, fields=LIST_FIELDS)
    truncated = _attach_root_io(obs, start, end, extra) or truncated
    score_rows, score_trunc = scores(start, end)
    full_questions = {}  # 검색에만 쓴다. 응답에는 싣지 않는다.
    traces = group_traces(obs, _feedback_map(score_rows), full_questions)
    facets = _facets(traces, params, full_questions)
    traces = [trace for trace in traces if _matches(trace, params, full_questions=full_questions)]
    offset = _offset(params)
    page = traces[offset:offset + LIST_PAGE]
    # 라벨은 대화보다 늦게 붙으므로 기간 끝(to)으로 자르지 않는다.
    labels, _ = _pages("/api/public/v3/scores", {
        "limit": PAGE_SIZE, "fields": SCORE_FIELDS, "name": PII_SCORE, "fromTimestamp": _iso(start)})
    labels = _pii_map(labels)
    for trace in page:
        trace["pii_status"] = labels.get(trace["trace_id"])
    nxt = offset + LIST_PAGE if offset + LIST_PAGE < len(traces) else None
    return {
        "configured": True,
        "results": page,
        "count": len(traces),
        "next_cursor": None if nxt is None else str(nxt),
        "truncated": truncated or score_trunc,
        "facets": facets,
    }


def _node(row):
    usage = _usage(row)
    start, end = _parse_time(row.get("startTime")), _parse_time(row.get("endTime") or row.get("startTime"))
    prompt = row.get("prompt") if isinstance(row.get("prompt"), dict) else {}
    inp, cut_in = _clip(row.get("input"))
    out, cut_out = _clip(row.get("output"))
    meta, cut_meta = _clip(_meta(row))
    return {
        "id": row.get("id"),
        "parent_id": row.get("parentObservationId"),
        "trace_id": row.get("traceId"),
        "type": row.get("type"),
        "name": row.get("name"),
        "start_time": row.get("startTime"),
        "end_time": row.get("endTime"),
        "latency_ms": _ms(start, end),
        "model": row.get("model") or row.get("providedModelName"),
        "input_tokens": int(usage["input"]),
        "output_tokens": int(usage["output"]),
        "total_tokens": int(usage["total"]),
        "cache_tokens": int(usage["cache"]),
        "cost": round(usage["cost"], 8),
        "cost_input": round(usage["cost_input"], 8),
        "cost_cache": round(usage["cost_cache"], 8),
        "cost_output": round(usage["cost_output"], 8),
        "cost_reasoning": round(usage["cost_reasoning"], 8),
        "level": row.get("level"),
        "status_message": row.get("statusMessage"),
        "input": inp,
        "output": out,
        "prompt_name": row.get("promptName") or prompt.get("name"),
        "prompt_version": row.get("promptVersion") if row.get("promptVersion") is not None else prompt.get("version"),
        "metadata": meta,
        "truncated": cut_in or cut_out or cut_meta,
        "children": [],
    }


def trace_detail(trace_id):
    if not TRACE_ID.match(trace_id or ""):
        raise LangfuseAdminError("trace_id가 올바르지 않습니다.", 400)
    payload_rows, truncated = _pages("/api/public/v2/observations", {
        "limit": PAGE_SIZE, "fields": OBS_FIELDS, "traceId": trace_id,
    })
    if not payload_rows:
        raise LangfuseAdminError("해당 trace를 찾지 못했습니다.", 404)
    nodes = [_node(row) for row in payload_rows if row.get("id")]
    roots = _tree(nodes)
    score_rows, _ = _pages("/api/public/v3/scores", {"limit": PAGE_SIZE, "fields": SCORE_FIELDS, "traceId": trace_id})
    project_id = _project_id(payload_rows)
    summary = group_traces(payload_rows, _feedback_map(score_rows))[0]
    return {
        "configured": True,
        **summary,
        "tree": roots,
        "answer": final_answer(roots),
        "pii_status": _pii_map(score_rows).get(trace_id),
        "scores": [{
            "id": s.get("id"), "name": s.get("name"), "value": s.get("value"),
            "data_type": s.get("dataType"), "comment": s.get("comment"),
        } for s in score_rows],
        "truncated": truncated or any(node.get("truncated") for node in nodes),
        "langfuse_url": trace_url(project_id, trace_id),
    }


def logs(params):
    start, end = period(params)
    wanted = (params.get("level") or "").upper()
    levels = [wanted] if wanted in ("WARNING", "ERROR") else ["WARNING", "ERROR"]
    rows, truncated = [], False
    project_id = ""
    for level in levels:
        chunk, cut = observations(start, end, {"level": level}, fields="core,basic,time,trace_context")
        truncated = truncated or cut
        rows.extend(chunk)
        project_id = project_id or _project_id(chunk)
    rows.sort(key=lambda r: r.get("startTime") or "", reverse=True)
    offset = _offset(params)
    page = rows[offset:offset + LIST_PAGE]
    nxt = offset + LIST_PAGE if offset + LIST_PAGE < len(rows) else None
    return {
        "configured": True,
        "results": [{
            "id": r.get("id"),
            "trace_id": r.get("traceId"),
            "name": r.get("name"),
            "type": r.get("type"),
            "level": r.get("level"),
            "status_message": r.get("statusMessage"),
            "start_time": r.get("startTime"),
            "langfuse_url": trace_url(r.get("projectId") or project_id, r.get("traceId")),
        } for r in page],
        "count": len(rows),
        "next_cursor": None if nxt is None else str(nxt),
        "truncated": truncated,
    }
