"""Admin prompt registry, labels, versions, and gated playground."""
import logging
import os
import re
import time
from urllib.parse import quote

import httpx
from django.conf import settings

from llm.service import langfuse_admin as lf
from llm.service import llmops_budget

log = logging.getLogger(__name__)

NAME = re.compile(r"^kbo/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")
LABELS = ("production", "staging")
VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
DEFAULT_RATE = {"input": 5.0, "output": 15.0}
RATES = {"gpt-6-luna": {"input": 0.10, "output": 0.50}}
PLAY_TIMEOUT = 30.0
PLAY_SCOPE = "playground"


class PromptError(lf.LangfuseAdminError):
    pass


def _name(value):
    name = (value or "").strip()
    if not NAME.match(name) or ".." in name:
        raise PromptError("프롬프트 이름이 올바르지 않습니다.", 400)
    return name


def _encoded(name):
    return quote(name, safe="")


def _request(method, path, *, params=None, json=None):
    if not lf.configured():
        raise PromptError("Langfuse가 설정되지 않았습니다.", 503)
    host = os.environ["LANGFUSE_HOST"].rstrip("/")
    try:
        response = httpx.request(
            method, host + path, params=params or {}, json=json,
            auth=(os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]),
            timeout=lf.TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise PromptError("Langfuse에 연결하지 못했습니다.") from exc
    if response.status_code == 404:
        raise PromptError("해당 프롬프트를 찾지 못했습니다.", 404)
    if response.status_code >= 400:
        raise PromptError(f"Langfuse HTTP {response.status_code}")
    if not response.content:
        return {}
    try:
        payload = response.json()
    except ValueError as exc:
        raise PromptError("Langfuse 응답을 읽지 못했습니다.") from exc
    if not isinstance(payload, dict):
        raise PromptError("Langfuse 응답 형식이 올바르지 않습니다.")
    return payload


def _get_prompt(name, version=None, label=None):
    params = {"resolve": "false"}
    if version is not None:
        params["version"] = version
    if label:
        params["label"] = label
    return _request("GET", f"/api/public/v2/prompts/{_encoded(name)}", params=params)


def _text(row):
    prompt = row.get("prompt")
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        parts = []
        for item in prompt:
            if isinstance(item, dict):
                parts.append(f"{item.get('role', '')}: {item.get('content', '')}")
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return "" if prompt is None else str(prompt)


def _labels(row):
    labels = row.get("labels") or []
    return [str(item) for item in labels if item]


def _updated(row):
    return row.get("updatedAt") or row.get("createdAt") or row.get("lastUpdatedAt") or ""


def _stats(params):
    start, end = lf.period(params)
    obs, trunc_o = lf.observations(start, end, fields="core,basic,time,model,usage,prompt,metrics,trace_context")
    score_rows, trunc_s = lf.scores(start, end)
    feedback = lf._feedback_map(score_rows)
    stats = {}
    for row in obs:
        prompt = row.get("prompt") if isinstance(row.get("prompt"), dict) else {}
        name = row.get("promptName") or prompt.get("name")
        version = row.get("promptVersion") if row.get("promptVersion") is not None else prompt.get("version")
        if not name or not str(name).startswith("kbo/"):
            continue
        key = (name, version)
        slot = stats.setdefault(key, {"calls": 0, "latency": [], "cost": 0.0, "thumbs_down": 0, "traces": set()})
        slot["calls"] += 1
        latency = lf._ms(lf._parse_time(row.get("startTime")), lf._parse_time(row.get("endTime") or row.get("startTime")))
        if latency is not None:
            slot["latency"].append(latency)
        slot["cost"] += lf._usage(row)["cost"]
        tid = row.get("traceId")
        if tid and feedback.get(tid) == "down" and tid not in slot["traces"]:
            slot["thumbs_down"] += 1
            slot["traces"].add(tid)
    return stats, trunc_o or trunc_s, lf._project_id(obs)


def _version_metrics(st):
    st = st or {"calls": 0, "latency": [], "cost": 0.0, "thumbs_down": 0}
    return {
        "calls": st["calls"],
        "avg_latency_ms": int(sum(st["latency"]) / len(st["latency"])) if st["latency"] else None,
        "cost": round(st["cost"], 8),
        "thumbs_down": st["thumbs_down"],
    }


def catalog(params):
    listed, trunc_p = lf._paged_offset("/api/public/v2/prompts", {"limit": lf.PAGE_SIZE})
    stats, trunc_s, project_id = _stats(params)
    results = []
    for item in listed:
        name = item.get("name") or ""
        if not name.startswith("kbo/"):
            continue
        versions = item.get("versions") or []
        if isinstance(versions, int):
            versions = [versions]
        labels_by_ver, updated_by_ver = {}, {}
        for label in LABELS:
            try:
                labeled = _get_prompt(name, label=label)
            except PromptError as exc:
                if exc.status != 404:
                    raise
                continue
            ver = labeled.get("version")
            labels_by_ver[ver] = _labels(labeled)
            updated_by_ver[ver] = _updated(labeled)
        rows = []
        for version in versions:
            rows.append({
                "version": version,
                "labels": labels_by_ver.get(version, []),
                "updated_at": updated_by_ver.get(version) or item.get("lastUpdatedAt") or "",
                **_version_metrics(stats.get((name, version))),
            })
        rows.sort(key=lambda row: row["version"] or 0, reverse=True)
        results.append({
            "name": name,
            "labels": item.get("labels") or [],
            "updated_at": item.get("lastUpdatedAt") or (rows[0]["updated_at"] if rows else ""),
            "versions": rows,
            "langfuse_url": lf.prompt_url(project_id, name),
        })
    results.sort(key=lambda row: row["name"])
    return {"configured": True, "results": results, "truncated": trunc_p or trunc_s}


def detail(params):
    name = _name(params.get("name"))
    listed, _ = lf._paged_offset("/api/public/v2/prompts", {"limit": lf.PAGE_SIZE, "name": name})
    meta = next((row for row in listed if row.get("name") == name), None)
    if meta is None:
        raise PromptError("해당 프롬프트를 찾지 못했습니다.", 404)
    versions = meta.get("versions") or []
    if isinstance(versions, int):
        versions = [versions]
    stats, trunc, project_id = _stats(params)
    rows = []
    production = None
    for version in versions:
        row = _get_prompt(name, version=version)
        labels = _labels(row)
        if "production" in labels:
            production = version
        rows.append({
            "version": version,
            "labels": labels,
            "updated_at": _updated(row),
            "commit_message": row.get("commitMessage") or "",
            "type": row.get("type") or "text",
            "prompt": _text(row),
            "variables": sorted(set(VAR.findall(_text(row)))),
            **_version_metrics(stats.get((name, version))),
        })
    rows.sort(key=lambda row: row["version"] or 0, reverse=True)
    return {
        "configured": True, "name": name, "production_version": production, "versions": rows,
        "truncated": trunc, "langfuse_url": lf.prompt_url(project_id, name),
    }


def promote_preview(params):
    name = _name(params.get("name"))
    try:
        version = int(params.get("version"))
    except (TypeError, ValueError) as exc:
        raise PromptError("버전 번호가 올바르지 않습니다.", 400) from exc
    label = (params.get("label") or "production").strip()
    if label not in LABELS:
        raise PromptError("라벨은 production 또는 staging만 가능합니다.", 400)
    target = _get_prompt(name, version=version)
    current = None
    try:
        current = _get_prompt(name, label=label)
    except PromptError as exc:
        if exc.status != 404:
            raise
    current_text = _text(current) if current else ""
    target_text = _text(target)
    return {
        "configured": True, "name": name, "label": label,
        "current_version": None if current is None else current.get("version"),
        "target_version": version,
        "current_prompt": current_text,
        "target_prompt": target_text,
        "warning": "답변 동작 변경 — EVALUATION_CRITERIA.md 절차 필요",
    }


def _audit(user, action, result, **fields):
    extra = " ".join(f"{key}={value}" for key, value in fields.items())
    log.info("llmops_prompts actor=%s action=%s result=%s %s",
             getattr(user, "username", ""), action, result, extra)


def set_labels(user, payload):
    try:
        name = _name(payload.get("name"))
        try:
            version = int(payload.get("version"))
        except (TypeError, ValueError) as exc:
            raise PromptError("버전 번호가 올바르지 않습니다.", 400) from exc
        labels = payload.get("labels")
        if not isinstance(labels, list) or not labels:
            raise PromptError("보낼 라벨만 지정해 주세요.", 400)
        cleaned = []
        for item in labels:
            label = str(item).strip()
            if label not in LABELS:
                raise PromptError("라벨은 production 또는 staging만 가능합니다.", 400)
            if label not in cleaned:
                cleaned.append(label)
        result = _request("PATCH", f"/api/public/v2/prompts/{_encoded(name)}/versions/{version}", json={"newLabels": cleaned})
    except PromptError as exc:
        _audit(user, "labels", "fail", name=payload.get("name"), version=payload.get("version"), status=exc.status)
        raise
    _audit(user, "labels", "ok", name=name, version=version, labels=",".join(cleaned))
    return {"configured": True, "name": name, "version": version, "labels": _labels(result) or cleaned}


def create_version(user, payload):
    try:
        name = _name(payload.get("name"))
        prompt = payload.get("prompt")
        message = (payload.get("commit_message") or "").strip()
        if not isinstance(prompt, str) or not prompt.strip():
            raise PromptError("프롬프트 내용이 필요합니다.", 400)
        if not message:
            raise PromptError("커밋 메시지가 필요합니다.", 400)
        if payload.get("labels"):
            raise PromptError("새 버전에는 라벨을 붙이지 않습니다.", 400)
        created = _request("POST", "/api/public/v2/prompts", json={
            "name": name, "prompt": prompt, "type": "text", "labels": [], "commitMessage": message,
        })
    except PromptError as exc:
        _audit(user, "create", "fail", name=payload.get("name"), status=exc.status)
        raise
    version = created.get("version")
    _audit(user, "create", "ok", name=name, version=version)
    return {"configured": True, "name": name, "version": version, "labels": _labels(created), "prompt": _text(created)}


def app_models():
    names = []
    for value in (
        os.getenv("LLM_MODEL") or "gpt-6-luna",
        os.getenv("RESEARCH_MODEL") or "gpt-6-luna",
        os.getenv("PLACE_EVIDENCE_MODEL") or os.getenv("LLM_MODEL") or "gpt-6-luna",
    ):
        if value and value not in names:
            names.append(value)
    return names


def _enabled():
    return os.getenv("LLMOPS_PLAYGROUND_ENABLED", "").strip().lower() in ("1", "true", "yes")


def _cap():
    raw = os.getenv("LLMOPS_PLAYGROUND_DAILY_USD", "").strip()
    try:
        cap = float(raw)
    except ValueError:
        cap = 0.0
    return cap if cap > 0 else 0.0


def playground_config():
    return {
        "configured": lf.configured(),
        "enabled": _enabled(),
        "daily_cap_usd": _cap(),
        "spent_usd": llmops_budget.spent(PLAY_SCOPE),
        "models": app_models(),
    }


def compile_text(text, variables):
    values = variables if isinstance(variables, dict) else {}

    def repl(match):
        key = match.group(1)
        return str(values[key]) if key in values else match.group(0)

    return VAR.sub(repl, text or "")


def _messages_from_input(raw):
    value = raw
    if isinstance(raw, str):
        try:
            import json
            value = json.loads(raw)
        except ValueError:
            return [{"role": "user", "content": raw}]
    if isinstance(value, dict) and isinstance(value.get("messages"), list):
        out = []
        for item in value["messages"]:
            if isinstance(item, dict) and item.get("content") is not None:
                out.append({"role": item.get("role") or "user", "content": item.get("content")})
        if out:
            return out
    if isinstance(value, list):
        return _messages_from_input({"messages": value})
    if isinstance(value, dict) and isinstance(value.get("content"), str):
        return [{"role": value.get("role") or "user", "content": value["content"]}]
    return [{"role": "user", "content": str(raw or "")}]


def replay_input(trace_id, obs_id):
    if not lf.TRACE_ID.match(trace_id or "") or not lf.TRACE_ID.match(obs_id or ""):
        raise PromptError("trace 또는 observation id가 올바르지 않습니다.", 400)
    rows, _ = lf._pages("/api/public/v2/observations", {
        "limit": lf.PAGE_SIZE, "fields": lf.OBS_FIELDS, "traceId": trace_id,
    })
    row = next((item for item in rows if item.get("id") == obs_id), None)
    if row is None:
        raise PromptError("해당 observation을 찾지 못했습니다.", 404)
    prompt = row.get("prompt") if isinstance(row.get("prompt"), dict) else {}
    return {
        "configured": True,
        "trace_id": trace_id,
        "observation_id": obs_id,
        "messages": _messages_from_input(row.get("input")),
        "model": row.get("model") or row.get("providedModelName"),
        "prompt_name": row.get("promptName") or prompt.get("name"),
        "prompt_version": row.get("promptVersion") if row.get("promptVersion") is not None else prompt.get("version"),
    }


def _cost(model, incoming, outgoing):
    rate = next((v for k, v in RATES.items() if (model or "").startswith(k)), DEFAULT_RATE)
    return round((incoming * rate["input"] + outgoing * rate["output"]) / 1_000_000, 8)


def _invoke(model, messages):
    from langchain_openai import ChatOpenAI
    llm = ChatOpenAI(
        model=model, timeout=PLAY_TIMEOUT, max_retries=0, reasoning_effort="medium",
        use_responses_api=True, max_tokens=getattr(settings, "USAGE_MAX_CALL_OUTPUT_TOKENS", 4000),
    )
    started = time.perf_counter()
    result = llm.invoke(messages)
    latency = int((time.perf_counter() - started) * 1000)
    usage = getattr(result, "usage_metadata", None) or {}
    incoming = int(usage.get("input_tokens") or 0)
    outgoing = int(usage.get("output_tokens") or 0)
    content = result.content if isinstance(result.content, str) else str(result.content)
    return {"output": content, "input_tokens": incoming, "output_tokens": outgoing, "latency_ms": latency,
            "cost": _cost(model, incoming, outgoing)}


def _guard_run():
    if not _enabled():
        raise PromptError("플레이그라운드가 꺼져 있습니다.", 403)
    cap = _cap()
    if cap <= 0:
        raise PromptError("플레이그라운드 일 비용 상한이 없습니다.", 403)
    return cap


def _max_cost(model, messages):
    rate = next((v for k, v in RATES.items() if (model or "").startswith(k)), DEFAULT_RATE)
    text = "".join(str(item.get("content") or "") for item in messages)
    incoming = max(1, (len(text) + 3) // 4)
    outgoing = int(getattr(settings, "USAGE_MAX_CALL_OUTPUT_TOKENS", 4000))
    return round((incoming * rate["input"] + outgoing * rate["output"]) / 1_000_000, 8)


def _run_once(model, messages):
    try:
        return _invoke(model, messages)
    except Exception as exc:
        raise PromptError("모델 호출에 실패했습니다.") from exc


def _run_reserved(model, messages, cap):
    try:
        token = llmops_budget.reserve(PLAY_SCOPE, _max_cost(model, messages), cap)
    except llmops_budget.BudgetExceeded as exc:
        raise PromptError("플레이그라운드 일 비용 상한에 도달했습니다.", 429) from exc
    actual = 0
    try:
        one = _run_once(model, messages)
        actual = one["cost"]
        return one
    finally:
        llmops_budget.settle(token, actual)


def run_playground(user, payload):
    try:
        cap = _guard_run()
        model = (payload.get("model") or "").strip()
        if model not in app_models():
            raise PromptError("앱 설정에 있는 모델만 실행할 수 있습니다.", 400)
        compare = payload.get("compare_version")
        results = []
        if payload.get("trace") and payload.get("obs") and not payload.get("name"):
            replay = replay_input(payload.get("trace"), payload.get("obs"))
            one = _run_reserved(model, replay["messages"], cap)
            results.append({"version": replay.get("prompt_version"), **one})
            _audit(user, "playground-replay", "ok", model=model, trace=payload.get("trace"), obs=payload.get("obs"))
            return {"configured": True, "results": results, "replay": True, "spent_usd": llmops_budget.spent(PLAY_SCOPE)}
        name = _name(payload.get("name"))
        try:
            version = int(payload.get("version"))
        except (TypeError, ValueError) as exc:
            raise PromptError("버전 번호가 올바르지 않습니다.", 400) from exc
        variables = payload.get("variables") if isinstance(payload.get("variables"), dict) else {}
        user_text = payload.get("input") if isinstance(payload.get("input"), str) else ""
        versions = [version]
        if compare not in (None, ""):
            try:
                versions.append(int(compare))
            except (TypeError, ValueError) as exc:
                raise PromptError("비교 버전이 올바르지 않습니다.", 400) from exc
        if payload.get("trace") and payload.get("obs"):
            replay = replay_input(payload.get("trace"), payload.get("obs"))
            base_messages = replay["messages"]
        else:
            replay = None
            base_messages = None
        pending = []
        for ver in versions:
            prompt = _text(_get_prompt(name, version=ver))
            compiled = compile_text(prompt, variables)
            if base_messages:
                messages = [{"role": "system", "content": compiled}] + [
                    m for m in base_messages if (m.get("role") or "") != "system"
                ]
            else:
                messages = [{"role": "system", "content": compiled}]
                if user_text:
                    messages.append({"role": "user", "content": user_text})
            pending.append((ver, compiled, messages, _max_cost(model, messages)))
        tokens = []
        try:
            for _ver, _compiled, _messages, cost in pending:
                try:
                    tokens.append(llmops_budget.reserve(PLAY_SCOPE, cost, cap))
                except llmops_budget.BudgetExceeded as exc:
                    raise PromptError("플레이그라운드 일 비용 상한에 도달했습니다.", 429) from exc
            for index, (ver, compiled, messages, _cost) in enumerate(pending):
                actual = 0
                try:
                    one = _run_once(model, messages)
                    actual = one["cost"]
                    results.append({"version": ver, "compiled": compiled, **one})
                finally:
                    llmops_budget.settle(tokens[index], actual)
                    tokens[index] = None
        finally:
            for token in tokens:
                if token is not None:
                    llmops_budget.settle(token, 0)
        _audit(user, "playground", "ok", name=name, versions=",".join(str(v) for v in versions), model=model)
        return {
            "configured": True, "results": results, "replay": bool(replay),
            "spent_usd": llmops_budget.spent(PLAY_SCOPE),
        }
    except PromptError as exc:
        _audit(user, "playground", "fail", status=exc.status)
        raise
