"""LLMOps 운영: 알림 규칙, 이상 탐지, 토픽 군집. Langfuse 오류를 0으로 위장하지 않는다."""
import ipaddress
import math
import re
import socket
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from llm.models import LlmopsAlertEvent, LlmopsAlertRule, LlmopsTopicCache
from llm.service import langfuse_admin, llmops_budget

METRICS = {key for key, _ in LlmopsAlertRule.METRICS}
# 웹훅 문장에 쓰는 이름. 화면과 같다(모델 choices 를 바꾸면 마이그레이션이 생긴다).
METRIC_TEXT = {"hourly_cost": "시간당 비용", "p95_latency": "느린 응답", "error_rate": "오류율",
               "thumbs_down_rate": "아쉬워요 비율", "jev_reject_rate": "답변 거절률"}
RATIO_METRICS = ("error_rate", "thumbs_down_rate", "jev_reject_rate")  # 0~1로 저장·비교한다
ANOMALY_METRICS = ("cost", "p95_latency", "error_rate", "thumbs_down_rate")
DEFAULT_N = 50
MAX_N = 200
TOKEN = re.compile(r"[가-힣A-Za-z0-9]{2,}")
STOP = {"알려줘", "어디", "어디야", "얼마", "얼마야", "있어", "근처", "추천", "해줘", "뭐야", "오늘", "내일"}
WEBHOOK_TIMEOUT = 8.0


EMBED_DAILY_CAP = 50  # embedded questions per day


class OpsError(langfuse_admin.LangfuseAdminError):
    def __init__(self, message, status=400):
        super().__init__(message, status)


def _now():
    return datetime.now(timezone.utc)


def _host_blocked(host):
    try:
        host = (host or "").encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise OpsError("웹훅 주소의 호스트 이름이 올바르지 않습니다.") from exc
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (not address.is_global) or address.is_multicast


def validate_webhook(url):
    if not isinstance(url, str) or not url or len(url) > 500:
        raise OpsError("웹훅 주소가 올바르지 않습니다.")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in url):
        raise OpsError("웹훅 주소에 제어문자나 공백을 넣을 수 없습니다.")
    try:
        parts = urlsplit(url)
        parts.port
    except ValueError as exc:
        raise OpsError("웹훅 주소가 올바르지 않습니다.") from exc
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise OpsError("웹훅 주소는 https이고 계정정보가 없어야 합니다.")
    if _host_blocked(parts.hostname):
        raise OpsError("사설·루프백 주소로는 알림을 보낼 수 없습니다.")
    return url


def _resolve_public(host):
    """Resolve once; every returned address must be public. Returns the first (the caller pins it)."""
    if _host_blocked(host):
        raise OpsError("사설·루프백 주소로는 알림을 보낼 수 없습니다.")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise OpsError("웹훅 주소의 호스트를 확인하지 못했습니다.", 502) from exc
    if not infos:
        raise OpsError("웹훅 주소의 호스트를 확인하지 못했습니다.", 502)
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if any((not a.is_global) or a.is_multicast for a in addresses):
        raise OpsError("사설·루프백 주소로는 알림을 보낼 수 없습니다.")
    return str(addresses[0])


def _mask_url(url):
    return f"https://{urlsplit(url).hostname}/…"


def rule_dict(rule):
    return {
        "id": rule.id, "name": rule.name, "metric": rule.metric, "period_hours": rule.period_hours,
        "threshold": rule.threshold, "webhook_url": _mask_url(rule.webhook_url), "cooldown_minutes": rule.cooldown_minutes,
        "enabled": rule.enabled, "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def event_dict(event):
    return {
        "id": event.id, "rule_id": event.rule_id, "rule_name": event.rule.name, "metric": event.rule.metric,
        "fired_at": event.fired_at.isoformat(), "metric_value": event.metric_value, "ok": event.ok,
        "status_code": event.status_code, "detail": event.detail,
    }


def parse_rule(data, current=None):
    name = str(data.get("name") if data.get("name") is not None else (current.name if current else "")).strip()
    metric = data.get("metric") if data.get("metric") is not None else (current.metric if current else "")
    if not name or len(name) > 80:
        raise OpsError("규칙 이름이 올바르지 않습니다.")
    if metric not in METRICS:
        raise OpsError("지원하지 않는 지표입니다.")
    try:
        period_hours = int(data.get("period_hours") if data.get("period_hours") is not None else (current.period_hours if current else 1))
        threshold = float(data.get("threshold") if data.get("threshold") is not None else (current.threshold if current else None))
        cooldown = int(data.get("cooldown_minutes") if data.get("cooldown_minutes") is not None else (current.cooldown_minutes if current else 60))
    except (TypeError, ValueError) as exc:
        raise OpsError("기간, 기준값, 재알림 간격이 올바르지 않습니다.") from exc
    if period_hours < 1 or period_hours > 168 or cooldown < 1 or cooldown > 10080 or not math.isfinite(threshold):
        raise OpsError("기간, 기준값, 재알림 간격이 올바르지 않습니다.")
    # 예전에 저장한 1 이상 값은 지표·기준값이 그대로면 이름 바꾸기와 끄기를 막지 않는다.
    kept = current is not None and metric == current.metric and math.isclose(threshold, current.threshold)
    if metric in RATIO_METRICS and not kept and not 0 <= threshold < 1:  # 1 이상이면 절대 울리지 않는다
        raise OpsError("비율 기준값은 0% 이상 100% 미만이어야 합니다.")
    webhook = data.get("webhook_url") or ""
    if current and webhook in ("", _mask_url(current.webhook_url)):  # UI echoes the masked value back
        webhook = current.webhook_url
    validate_webhook(webhook)
    enabled = data.get("enabled") if "enabled" in data else (current.enabled if current else True)
    if isinstance(enabled, str):
        enabled = enabled.lower() in ("1", "true", "yes")
    return {
        "name": name, "metric": metric, "period_hours": period_hours, "threshold": threshold,
        "webhook_url": webhook, "cooldown_minutes": cooldown, "enabled": bool(enabled),
    }


def list_rules():
    return [rule_dict(rule) for rule in LlmopsAlertRule.objects.all().order_by("id")]


def save_rule(data, rule_id=None):
    current = LlmopsAlertRule.objects.filter(pk=rule_id).first() if rule_id else None
    if rule_id and current is None:
        raise OpsError("규칙을 찾지 못했습니다.", 404)
    fields = parse_rule(data, current)
    if current and fields["metric"] != current.metric and current.events.exists():  # 이력의 값은 옛 지표의 단위다
        raise OpsError("발송 이력이 있는 규칙은 지표를 바꿀 수 없습니다. 새 규칙을 만들어 주세요.")
    if current is None:
        current = LlmopsAlertRule.objects.create(**fields)
    else:
        for key, value in fields.items():
            setattr(current, key, value)
        current.save()
    return rule_dict(current)


def delete_rule(rule_id):
    deleted, _ = LlmopsAlertRule.objects.filter(pk=rule_id).delete()
    if not deleted:
        raise OpsError("규칙을 찾지 못했습니다.", 404)


def list_events(limit=50):
    rows = LlmopsAlertEvent.objects.select_related("rule").all()[: max(1, min(int(limit or 50), 200))]
    return [event_dict(row) for row in rows]


def _window_traces(start, end):
    obs, truncated = langfuse_admin.observations(start, end, fields=langfuse_admin.LIST_FIELDS)
    truncated = langfuse_admin._attach_root_io(obs, start, end) or truncated
    scores, score_trunc = langfuse_admin.scores(start, end)
    return langfuse_admin.group_traces(obs, langfuse_admin._feedback_map(scores)), truncated or score_trunc


def _rate(part, whole):
    return round(part / whole, 4) if whole else None


def window_metrics(start, end):
    traces, truncated = _window_traces(start, end)
    hours = max((end - start).total_seconds() / 3600, 1 / 60)
    cost = sum(t.get("cost") or 0 for t in traces)
    latencies = [t["latency_ms"] for t in traces if t.get("latency_ms") is not None]
    jev = [t for t in traces if t.get("jev_allowed") is not None]
    feedback = [t for t in traces if t.get("feedback")]
    return {
        "hourly_cost": round(cost / hours, 8),
        "p95_latency": langfuse_admin._percentile(latencies, 95),
        "error_rate": _rate(sum(1 for t in traces if t.get("error")), len(traces)),
        "thumbs_down_rate": _rate(sum(1 for t in feedback if t.get("feedback") == "down"), len(feedback)),
        "jev_reject_rate": _rate(sum(1 for t in jev if t.get("jev_allowed") is False), len(jev)),
        "cost": round(cost, 8),
        "traces": len(traces),
        "truncated": truncated,
    }


def _in_cooldown(rule, now):
    last = rule.events.filter(ok=True).order_by("-fired_at").first()
    if last is None:
        return False
    return last.fired_at > now - timedelta(minutes=rule.cooldown_minutes)


def send_webhook(url, text):
    validate_webhook(url)
    parts = urlsplit(url)
    ip = _resolve_public(parts.hostname)
    # Pin the validated IP: connect to it directly (no second DNS lookup), keep Host header,
    # TLS SNI and certificate verification on the original hostname (httpcore sni_hostname extension).
    netloc = f"[{ip}]" if ":" in ip else ip
    target = parts._replace(netloc=netloc + (f":{parts.port}" if parts.port else "")).geturl()
    try:
        with httpx.Client(timeout=WEBHOOK_TIMEOUT, follow_redirects=False, trust_env=False) as client:
            response = client.post(
                target, json={"text": text}, headers={"Host": parts.netloc},
                extensions={"sni_hostname": parts.hostname},
            )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise OpsError("알림 전송에 실패했습니다.", 502) from exc
    if response.status_code >= 400:
        raise OpsError(f"웹훅 주소 응답 HTTP {response.status_code}", 502)
    return response.status_code


def _amount(metric, value):
    """저장값(비율 0~1, ms, USD)을 화면 단위(%, 초, $)의 글로. 유효숫자 6자리, 지수 표기 없음."""
    if metric in RATIO_METRICS:
        value *= 100
    elif metric == "p95_latency":
        value /= 1000
    text = format(Decimal(format(value, ".6g")), "f")
    if metric == "hourly_cost":
        return f"${text}"
    return f"{text}{'%' if metric in RATIO_METRICS else '초'}"


def evaluate_rule(rule, now=None, send=True):
    now = now or _now()
    start = now - timedelta(hours=rule.period_hours)
    snapshot = window_metrics(start, now)
    value = snapshot.get(rule.metric)
    result = {"rule_id": rule.id, "metric": rule.metric, "value": value, "threshold": rule.threshold,
              "fired": False, "skipped": None, "truncated": snapshot["truncated"]}
    if value is None or value <= rule.threshold:
        return result
    if _in_cooldown(rule, now):
        result["skipped"] = "cooldown"
        return result
    if not send:
        result["fired"] = True
        return result
    text = (f"[LLMOps] {rule.name}: {METRIC_TEXT[rule.metric]} {_amount(rule.metric, value)}"
            f" > 기준 {_amount(rule.metric, rule.threshold)} (최근 {rule.period_hours}시간)")
    if snapshot["truncated"]:
        text += " ※ 표본 상한 도달: 실제 값은 더 클 수 있음"
    event = LlmopsAlertEvent(rule=rule, metric_value=value)
    try:
        event.status_code = send_webhook(rule.webhook_url, text)
        event.ok = True
        event.detail = "sent"
        result["fired"] = True
    except OpsError as exc:
        event.ok = False
        event.detail = str(exc)[:240]
        result["error"] = str(exc)
    event.save()
    result["event_id"] = event.id
    return result


def run_alerts(now=None):
    now = now or _now()
    if not langfuse_admin.configured():
        raise langfuse_admin.LangfuseAdminError("Langfuse가 설정되지 않았습니다.", 503)
    return [evaluate_rule(rule, now) for rule in LlmopsAlertRule.objects.filter(enabled=True).order_by("id")]


def _day_start(value):
    return value.astimezone(langfuse_admin.KST).replace(hour=0, minute=0, second=0, microsecond=0)


def _day_metric(traces, metric):
    if metric == "cost":
        # 대화가 없는 날의 비용은 0이 아니라 값 없음: 0을 넣으면 중앙값이 0이 되어 정상인 날이 모두 이상이 된다.
        return round(sum(t.get("cost") or 0 for t in traces), 8) if traces else None
    if metric == "p95_latency":
        return langfuse_admin._percentile([t["latency_ms"] for t in traces if t.get("latency_ms") is not None], 95)
    if metric == "error_rate":
        return _rate(sum(1 for t in traces if t.get("error")), len(traces))
    feedback = [t for t in traces if t.get("feedback")]
    return _rate(sum(1 for t in feedback if t.get("feedback") == "down"), len(feedback))


def anomalies(params):
    start, end = langfuse_admin.period(params)
    metric = params.get("metric") or "cost"
    if metric not in ANOMALY_METRICS:
        raise OpsError("지원하지 않는 이상 탐지 지표입니다.")
    try:
        multiplier = float(params.get("multiplier") or 2)
    except (TypeError, ValueError) as exc:
        raise OpsError("평소 대비 값이 올바르지 않습니다.") from exc
    if not math.isfinite(multiplier) or multiplier <= 1:
        raise OpsError("평소 대비 값은 1보다 커야 합니다.")
    lookback = _day_start(start) - timedelta(days=7)
    traces, truncated = _window_traces(lookback, end)
    buckets = defaultdict(list)
    for trace in traces:
        stamp = langfuse_admin._parse_time(trace.get("start_time"))
        if stamp:
            buckets[_day_start(stamp)].append(trace)
    days = []
    cursor = _day_start(start)
    last = _day_start(end)
    while cursor <= last:
        value = _day_metric(buckets.get(cursor, []), metric)
        prev = [_day_metric(buckets.get(cursor - timedelta(days=offset), []), metric) for offset in range(1, 8)]
        usable = [item for item in prev if item is not None]
        base = statistics.median(usable) if usable else None
        flagged = False
        if value is not None and base is not None:
            flagged = value > base * multiplier if base > 0 else value > 0
        days.append({
            "date": cursor.strftime("%Y-%m-%d"), "value": value, "median_7d": None if base is None else round(base, 8),
            "anomaly": flagged, "traces": len(buckets.get(cursor, [])),
        })
        cursor += timedelta(days=1)
    return {
        "configured": True, "from": langfuse_admin._iso(start), "to": langfuse_admin._iso(end),
        "metric": metric, "multiplier": multiplier, "days": days,
        "anomalies": [row for row in days if row["anomaly"]], "truncated": truncated,
    }


def _limit(params):
    try:
        limit = int(params.get("limit") or DEFAULT_N)
    except (TypeError, ValueError) as exc:
        raise OpsError("limit가 올바르지 않습니다.") from exc
    if limit < 1 or limit > MAX_N:
        raise OpsError(f"limit는 1–{MAX_N}입니다.")
    return limit


def _keywords(text):
    return [token for token in TOKEN.findall(text or "") if token not in STOP]


def _href(trace_ids):
    return "/admin/llmops?tab=traces&trace_ids=" + ",".join(trace_ids)


def _cluster(label, rows):
    trace_ids = [row["trace_id"] for row in rows]
    return {
        "label": label, "size": len(rows),
        "trace_ids": trace_ids,
        "questions": [row["question"] for row in rows[:5]],
        "href": _href(trace_ids),
    }


def cluster_keywords(items):
    groups = defaultdict(list)
    freq = defaultdict(int)
    parsed = []
    for item in items:
        keys = _keywords(item["question"])
        parsed.append((item, keys))
        for key in set(keys):
            freq[key] += 1
    for item, keys in parsed:
        label = max(keys, key=lambda key: (freq[key], len(key), key)) if keys else "기타"
        groups[label].append(item)
    clusters = []
    for label, rows in groups.items():
        clusters.append(_cluster(label, rows))
    clusters.sort(key=lambda row: (-row["size"], row["label"]))
    return clusters


def _embed_enabled(flag):
    return bool(flag) and langfuse_admin.env_flag("LLMOPS_TOPICS_EMBED")


def _cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if not na or not nb else dot / (na * nb)


def cluster_embed(items):
    from llm.v2.club.retrieval import embed_many
    vectors = embed_many([item["question"] or item["trace_id"] for item in items])
    groups = []  # ponytail: greedy cosine 0.82; replace with proper clustering if quality matters
    for item, vector in zip(items, vectors):
        placed = False
        for group in groups:
            if _cosine(vector, group["centroid"]) >= 0.82:
                group["rows"].append(item)
                n = len(group["rows"])
                group["centroid"] = [(c * (n - 1) + v) / n for c, v in zip(group["centroid"], vector)]
                placed = True
                break
        if not placed:
            groups.append({"centroid": list(vector), "rows": [item], "label": (_keywords(item["question"]) or ["기타"])[0]})
    clusters = []
    for group in groups:
        rows = group["rows"]
        clusters.append(_cluster(group["label"], rows))
    clusters.sort(key=lambda row: (-row["size"], row["label"]))
    return clusters, len(items)


def _topic_items(start, end, limit):
    traces, truncated = _window_traces(start, end)
    picked = []
    for trace in traces:
        if trace.get("feedback") == "down" or trace.get("jev_allowed") is False or trace.get("error"):
            question = (trace.get("question") or "").strip()
            if question:
                picked.append({"trace_id": trace["trace_id"], "question": question})
        if len(picked) >= limit:
            break
    return picked, truncated


def topics(params, refresh=False):
    start, end = langfuse_admin.period(params)
    limit = _limit(params)
    want_embed = str(params.get("embed") or "").lower() in ("1", "true", "yes")
    method = "embed" if _embed_enabled(want_embed) else "keyword"
    cached = LlmopsTopicCache.objects.filter(period_from=start, period_to=end, limit=limit, method=method).first()
    if cached and not refresh:
        payload = dict(cached.payload)
        # Cached rows may hold the old link without the tab parameter.
        payload["clusters"] = [{**row, "href": _href(row["trace_ids"])} for row in payload.get("clusters", [])]
        payload["cached"] = True
        return payload
    items, truncated = _topic_items(start, end, limit)
    embed_count = 0
    if method == "embed":
        try:
            token = llmops_budget.reserve("topics_embed", len(items), EMBED_DAILY_CAP)  # units: embedded questions
        except llmops_budget.BudgetExceeded as exc:
            raise OpsError("임베딩 일 상한을 넘었습니다.", 429) from exc
        try:
            clusters, embed_count = cluster_embed(items) if items else ([], 0)
        finally:
            llmops_budget.settle(token, len(items))
    else:
        clusters = cluster_keywords(items)
    payload = {
        "configured": True, "from": langfuse_admin._iso(start), "to": langfuse_admin._iso(end),
        "limit": limit, "method": method, "count": len(items), "clusters": clusters,
        "truncated": truncated, "cached": False, "embed_enabled": langfuse_admin.env_flag("LLMOPS_TOPICS_EMBED"),
    }
    LlmopsTopicCache.objects.update_or_create(
        period_from=start, period_to=end, limit=limit, method=method,
        defaults={"payload": payload, "embed_count": embed_count},
    )
    return payload
