"""LLMOps "에이전트" 탭(에이전트별 사용)과 "질문 분류" 탭(분류 모델 사용·판정이 애매한 질문·정답률)."""
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from llm.models import LlmopsEvalConfig
from llm.service import langfuse_admin, llmops_eval

CLASSIFIER = "TypeSafeClassifier"
BORDERLINE_BAND = 0.1
BORDERLINE_LIMIT = 20
SCORE_KEY = "eval_scores:jev"
GOLD_FILES = ("seed.json", "reviewed_boundary.json")  # 정답을 사람이 확인한 분류 문항


def gold_questions():
    """{문항 id: 질문}."""
    folder = Path(__file__).resolve().parents[1] / "v2" / "evaluation"
    return {row["id"]: row["input"] for name in GOLD_FILES
            for row in json.loads((folder / name).read_text(encoding="utf-8")) if row.get("part") == "semantic"}


def _labels(value):
    if not (isinstance(value, dict) and value.get("guard") in ("PASS", "NON_PASS")
            and value.get("course_request") in llmops_eval.COURSE_REQUESTS
            and isinstance(value.get("capabilities"), list) and all(isinstance(c, str) for c in value["capabilities"])):
        raise ValueError("결과의 판정 형식이 올바르지 않아요.")
    return value


def summarize_scores(files):
    """files: [(측정 시각, 파일 이름, run.py jev 결과)]. 문항 id로 합치고, 같은 문항은 성공한 실행 중 가장 최근 것을 쓴다."""
    merged = {}
    for _, name, payload in sorted(files, key=lambda item: item[0]):
        results = payload.get("results") if isinstance(payload, dict) and payload.get("part") == "jev" else None
        if not isinstance(results, list):
            raise ValueError(f"{name}: run.py jev 결과가 없는 파일이에요.")
        for row in results:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                raise ValueError(f"{name}: 결과에 문항 id가 없어요.")
            if "actual" in row:
                _labels(row["actual"])
                _labels(row.get("expected"))
                merged[row["id"]] = row
            else:  # 실행 오류
                merged.setdefault(row["id"], None)
    questions, tally, wrong = gold_questions(), Counter(), []
    if unknown := sorted(set(merged) - set(questions)):
        raise ValueError(f"정답 문항에 없는 id가 있어요: {', '.join(unknown[:5])}")
    for key, row in sorted((k, v) for k, v in merged.items() if v):
        actual, expected = row["actual"], row["expected"]
        tally["count"] += 1
        tally["non_pass" if expected["guard"] == "NON_PASS" else "pass"] += 1
        tally["guard"] += actual["guard"] == expected["guard"]
        tally["false_allow"] += expected["guard"] == "NON_PASS" and actual["guard"] == "PASS"
        tally["false_deny"] += expected["guard"] == "PASS" and actual["guard"] == "NON_PASS"
        tally["course"] += actual["course_request"] == expected["course_request"]
        differs = {name: [expected[name], actual[name]] for name in ("guard", "course_request")
                   if actual[name] != expected[name]}
        # run.py 의 채점 규칙: capability_oracle 이 없으면 정답 그대로, hold 면 질문 종류 채점에서 뺀다.
        oracle = row.get("capability_oracle") or {"required": expected["capabilities"], "allowed": expected["capabilities"]}
        if "hold" not in oracle:
            picked, required = set(actual["capabilities"]), set(oracle.get("required") or [])
            allowed = set(oracle.get("allowed") or [])
            tally["tp"] += len(picked & required)
            tally["fp"] += len(picked - allowed)
            tally["fn"] += len(required - picked)
            tally["graded"] += 1
            tally["exact"] += picked == set(expected["capabilities"])
            if not required <= picked <= allowed or picked & set(oracle.get("forbidden") or []):
                differs["capabilities"] = [expected["capabilities"], actual["capabilities"]]
        if differs:
            wrong.append({"id": key, "question": questions.get(key, key), **differs})
    if not tally["count"]:  # 전부 실행 오류면 저장된 점수를 0으로 덮지 않는다
        raise ValueError("채점된 문항이 없어요.")
    return {
        "measured_at": max(measured for measured, *_ in files).isoformat(),
        "count": tally["count"], "errors": len(merged) - tally["count"], "total": len(questions),
        "guard": [tally["guard"], tally["count"]],
        "false_allow": [tally["false_allow"], tally["non_pass"]],
        "false_deny": [tally["false_deny"], tally["pass"]],
        "precision": [tally["tp"], tally["tp"] + tally["fp"]],
        "recall": [tally["tp"], tally["tp"] + tally["fn"]],
        "exact": [tally["exact"], tally["graded"]],
        "course": [tally["course"], tally["count"]],
        "wrong": wrong,
    }


def save_scores(files, force=False):
    """force 가 아니면 저장된 것보다 채점 문항이 적거나 측정일이 오래된 결과로 덮지 않는다."""
    summary, old = summarize_scores(files), stored_scores()
    if old and not force and (summary["count"] < old["count"] or
                              datetime.fromisoformat(summary["measured_at"]) < datetime.fromisoformat(old["measured_at"])):
        raise ValueError(f"저장된 결과(문항 {old['count']}개, {old['measured_at'][:10]} 측정)보다 문항이 적거나 오래됐어요. "
                         "덮어쓰려면 --force 를 붙여 주세요.")
    row = llmops_eval._cfg(SCORE_KEY, summary)
    row.value = summary
    row.save(update_fields=["value", "updated_at"])
    return summary


def stored_scores():
    row = LlmopsEvalConfig.objects.filter(key=SCORE_KEY).first()
    return row.value if row else None


def _judgments(output):
    """분류 출력 중 선택 기준에 가까운 판정. 형식이 깨진 출력은 빈 목록."""
    from llm.v2.middleware.jev_guidelines import CAPABILITIES, NOUL_THRESHOLD

    def near(value):
        return type(value) in (int, float) and abs(value - NOUL_THRESHOLD) <= BORDERLINE_BAND

    data = langfuse_admin._parse_jsonish(output)
    answers = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(answers, dict):
        return []
    answers = {name: value for name, value in answers.items() if isinstance(value, dict)}
    guard = answers.get("guard", {})
    probabilities = guard.get("probabilities")
    passed = guard.get("choice") == "PASS"
    share = probabilities.get("PASS") if isinstance(probabilities, dict) else None
    found = [{"name": "guard", "score": share, "chosen": passed}] if near(share) else []
    if passed:  # classify 는 허용일 때만 질문 종류를 고른다
        for name in CAPABILITIES:
            noul = answers.get(name, {}).get("noul")
            if near(noul):
                found.append({"name": name, "score": noul, "chosen": noul >= NOUL_THRESHOLD})
    return found


def borderline(runs, questions):
    """기준에 가장 가까운 판정이 있는 대화부터 최대 BORDERLINE_LIMIT 개."""
    from llm.v2.middleware.jev_guidelines import NOUL_THRESHOLD

    def distance(item):
        return abs(item["score"] - NOUL_THRESHOLD)

    found = defaultdict(list)
    for run in runs:
        found[run.get("traceId")].extend(_judgments(run.get("output")))
    rows = [{"trace_id": trace_id, "question": questions.get(trace_id, ""), "judgments": sorted(items, key=distance)}
            for trace_id, items in found.items() if trace_id and items]
    return sorted(rows, key=lambda row: distance(row["judgments"][0]))[:BORDERLINE_LIMIT]


def _traced(params):
    """기간의 관측. 질문 글은 최상위 단계의 입력에서 온다."""
    start, end = langfuse_admin.period(params)
    obs, truncated = langfuse_admin.observations(start, end, fields=langfuse_admin.LIST_FIELDS)
    truncated = langfuse_admin._attach_root_io(obs, start, end) or truncated
    return start, end, obs, truncated


def agents_report(params):
    _, _, obs, truncated = _traced(params)
    return {"configured": True, "truncated": truncated,
            "agents": langfuse_admin._agent_rows(obs, langfuse_admin.group_traces(obs))}


def classifier_report(params):
    from llm.v2.middleware.jev_guidelines import CAPABILITIES

    start, end, obs, truncated = _traced(params)
    runs, cut = langfuse_admin.observations(start, end, {"name": CLASSIFIER}, fields="core,basic,time,io")
    runs = [run for run in runs if run.get("name") == CLASSIFIER]
    traces = langfuse_admin.group_traces(obs)
    latencies = [ms for run in runs if (ms := langfuse_admin._ms(
        langfuse_admin._parse_time(run.get("startTime")), langfuse_admin._parse_time(run.get("endTime")))) is not None]
    picked = Counter(name for trace in traces for name in trace["capabilities"])
    courses = Counter(str(trace["course_request"]).upper() for trace in traces if trace["course_request"])
    return {
        "configured": True,
        "truncated": truncated or cut,
        "classifier": {
            "runs": len(runs),
            "p50_ms": langfuse_admin._percentile(latencies, 50),
            "p95_ms": langfuse_admin._percentile(latencies, 95),
            "allowed": sum(trace["jev_allowed"] is True for trace in traces),
            "rejected": sum(trace["jev_allowed"] is False for trace in traces),
            "capabilities": sorted(({"name": name, "calls": picked[name]} for name in CAPABILITIES), key=lambda r: -r["calls"]),
            "course_requests": [{"name": name, "calls": courses[name]} for name in llmops_eval.COURSE_REQUESTS],
            "borderline": borderline(runs, {trace["trace_id"]: trace["question"] for trace in traces}),
        },
        "scores": stored_scores(),
        "gold_questions": len(gold_questions()),
    }
