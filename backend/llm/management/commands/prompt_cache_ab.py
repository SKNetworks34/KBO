"""질문 사이 Prompt Cache 비교(#17): 같은 질문을 현재 방식(A)과 앞부분 고정(B)에 번갈아 보낸다. 측정이 끝나면 지운다.

    python manage.py prompt_cache_ab                         호출 수와 예상 비용만 출력한다(기본, 모델 호출 없음)
    python manage.py prompt_cache_ab --live --max-usd 0.5    실제 모델·도구로 실행한다(비용 발생)
    python manage.py prompt_cache_ab --read <실행 이름>       Langfuse 기록에서 같은 표를 만든다(도구 정확도는 없다)

결과: /app/artifacts/chat_eval/<실행 이름>.jsonl (질문별 답변·도구 인자와 호출 상태·토큰·비용·trace_id) + 표
Langfuse: 세션이 실행 이름이고 태그가 arm:A|B, repeat:n, scenario:followup|mixed|course 다.
비용은 LLM 호출만 더한다. JEV 판정과 임베딩은 두 방식이 같고 Langfuse 에 비용이 없어, 상한을 셀 때만 어림값으로 더한다.
"""
import json
import os
import statistics
from collections import Counter
from datetime import datetime, timedelta
from unittest.mock import patch

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from llm.management.commands.chat_eval import OUT, grade, run_turn
from llm.management.commands.evaluate_courses import cost
from llm.v2.agent.common import MAIN_MODEL_CALL_BUDGET

SWITCH = {"A": "false", "B": "true"}  # PROMPT_CACHE_STABLE_PREFIX
NAMES = {"followup": "이어지는 질문", "mixed": "서로 다른 기능", "course": "코스"}
VENUE = ["get_transport", "get_facilities", "get_stadium", "get_stadium_contents", "search_kbo_documents"]
# 대화 = (화면 정보, [(질문, 기대 도구 묶음)]). 묶음마다 하나 이상 부르면 맞다(chat_eval 의 tools_all).
SCENARIOS = {
    "followup": [
        ({"stadium": "JAMSIL"}, [("여기 주차장 요금 알려줘", [VENUE]), ("지하철로 가면 몇 번 출구로 나가?", [VENUE]),
                                 ("유리병 들고 들어가도 돼?", [["search_kbo_documents", "get_stadium"]])]),
        (None, [("오늘 경기 전체 상태 보여줘", [["get_games"]]), ("내일은?", [["get_games"]]),
                ("그럼 내일 잠실 날씨는?", [["get_weather"]])]),
    ],
    "mixed": [(None, [turn]) for turn in (
        ("현재 KBO 팀 순위 알려줘", [["get_standings"]]),
        ("피치클락 시간이 몇 초야?", [["search_kbo_documents"]]),
        ("김도영 선수 프로필 소개해줘", [["search_players"]]),
        ("오늘 인천 문학경기장 날씨 어때? 비 와?", [["get_weather"]]),
        ("잠실역에서 잠실야구장까지 이동 경로와 소요 시간 알려줘", [["get_directions"]]),
    )],
    # 장소 판정 캐시(place_quality)가 비면 먼저 도는 방식만 LLM 비용을 내므로 코스 문항은 따로 센다
    "course": [(None, [("잠실 직관 코스 짜주고 그날 날씨도 알려줘", [["ask_course"], ["get_weather"]])])],
}

# 예상치 근거. 호출 수는 #4 실측(질문 8개에 LLM 21회)이고 나머지는 어림이다. 코스 생성 안의 호출은 코스 문항마다 COURSE_USD 를 더한다.
CALLS_PER_QUESTION = 21 / 8
INPUT_TOKENS = {"A": 11_200, "B": 16_200}  # 호출당: 시스템 7.2K + 도구 정의(A 평균 2K, B 전체 7K) + 대화·도구 결과 2K
OUTPUT_TOKENS = 600
JEV_USD = 0.0002  # 질문당 판정 1회(약 2.5K 토큰)와 임베딩
COURSE_USD = 0.002  # 코스 문항 하나의 코스 생성 안 LLM 호출


def upper(arm, calls):
    """LLM 을 calls 번 부르는 질문 하나의 비용. 캐시를 한 번도 못 읽고 입력을 모두 쓰기 단가로 낸다고 본다."""
    tokens = INPUT_TOKENS[arm]
    return calls * cost({"model": "gpt-6-luna", "input": tokens, "cache_write": tokens, "output": OUTPUT_TOKENS}) + JEV_USD


def plan(repeats):
    """(기록할 이름표, 화면 정보, 기대 도구, 새 대화인지). 반복마다 A/B 순서를 바꾼다."""
    for repeat in range(1, repeats + 1):
        for arm in ("AB" if repeat % 2 else "BA"):
            for scenario, talks in SCENARIOS.items():
                for context, turns in talks:
                    for i, (question, expected) in enumerate(turns):
                        yield {"arm": arm, "repeat": repeat, "scenario": scenario, "question": question}, context, expected, i == 0


def measured(turn, expected):
    """run_turn 결과에서 비교할 값만 뽑는다."""
    calls = []
    for model, used in turn["usage"].items():
        details = used.get("input_token_details") or {}
        calls.append({"model": model, "input": used["input_tokens"], "output": used["output_tokens"],
                      "cached": details.get("cache_read", 0), "cache_write": details.get("cache_creation", 0)})
    costs = [cost(call) for call in calls]
    if None in costs:
        raise ValueError(f"단가를 모르는 모델: {list(turn['usage'])}")
    status = {result["id"]: result["status"] for result in turn["tool_results"]}
    tools = [{"name": c["name"], "args": c["args"], "status": status.get(c["id"])} for c in turn["tool_calls"]]
    # 거절되거나 오류로 끝난 호출은 도구를 고른 것으로 치지 않는다(도구 정의를 모두 보는 B 만 유리해진다)
    fails = grade({"tools_all": expected}, {**turn, "tool_calls": [t for t in tools if t["status"] != "error"]})
    return {"tools": tools, "answer": turn["answer"],
            "fails": fails, "tool_ok": not any("도구" in fail for fail in fails), "latency_s": turn["latency_s"],
            "cost_usd": sum(costs), "input_tokens": sum(call["input"] for call in calls),
            "first_cached": ((turn["first_usage"] or {}).get("input_token_details") or {}).get("cache_read", 0)}


def langfuse_rows(run):
    """Langfuse 기록에서 같은 값을 읽는다. 도구 정확도는 실행 직후 표와 결과 파일에만 있다."""
    from llm.service import langfuse_admin as admin
    end, found = timezone.now(), []
    for only in ({"type": "GENERATION"}, {"parentObservationId": ""}):  # 모든 단계를 읽으면 조회 한도(2000개)를 넘는다
        rows, truncated = admin.observations(end - timedelta(days=30), end, {"sessionId": run, **only}, fields=admin.LIST_FIELDS)
        if truncated:
            raise CommandError("Langfuse 기록이 많아 일부만 읽었다")
        found += rows
    index = {row["id"]: row for row in found}
    roots = {row["traceId"]: row for row in found if not row.get("parentObservationId")}
    first = {}
    for row in sorted(found, key=lambda row: row["startTime"]):
        if admin._agent_call(row, index) == "supervisor":
            first.setdefault(row["traceId"], admin._usage(row)["cache"])
    rows = []
    for trace in admin.group_traces(list(index.values())):
        root = roots.get(trace["trace_id"]) or {}
        tags = dict(tag.partition(":")[::2] for tag in root.get("tags") or [])
        failed = root.get("level") == "ERROR"
        rows.append({"arm": tags.get("arm"), "repeat": int(tags.get("repeat", 0)), "scenario": tags.get("scenario"),
                     "error": failed,  # 실패한 질문에 기록이 없으면 0 이 아니라 모르는 값이다
                     "cost_usd": None if failed and not trace["cost"] else trace["cost"],
                     "input_tokens": None if failed and not trace["input_tokens"] else trace["input_tokens"],
                     "first_cached": first.get(trace["trace_id"], 0), "latency_s": trace["latency_ms"] / 1000, "tool_ok": None})
    if not rows:
        raise CommandError(f"Langfuse 에 {run} 기록이 없다")
    return rows


def total(rows, key, form):
    """실패한 질문도 기록된 값은 더한다. 값을 모르는 질문은 0 으로 치지 않고 따로 센다."""
    known = [row[key] for row in rows if row.get(key) is not None]
    unknown = len(rows) - len(known)
    if unknown and not known:
        return "모름"
    return format(sum(known), form) + (f" (+모름 {unknown})" if unknown else "")


class Command(BaseCommand):
    help = "질문 사이 Prompt Cache A/B 비교(#17). 기본은 dry-run 이다"

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true", help="실제 모델·도구로 실행한다(비용 발생)")
        parser.add_argument("--max-usd", type=float, default=0.5,
                            help="어림 상한. 쓴 금액에 다음 질문 예약액을 더해 넘으면 멈춘다. 마지막 질문과 하위 에이전트 호출만큼 넘을 수 있다")
        parser.add_argument("--repeat", type=int, default=3)
        parser.add_argument("--run", default="", help="실행 이름(결과 파일과 Langfuse 세션)")
        parser.add_argument("--read", default="", help="모델을 부르지 않고 이 실행의 Langfuse 기록을 요약한다")

    def handle(self, *args, **o):
        if o["read"]:
            return self.show(langfuse_rows(o["read"]))
        steps = list(plan(o["repeat"]))
        arms = Counter(label["arm"] for label, *_ in steps)
        estimate = (sum(count * upper(arm, CALLS_PER_QUESTION) for arm, count in arms.items())
                    + COURSE_USD * sum(label["scenario"] == "course" for label, *_ in steps))
        self.stdout.write(f"질문 {len(steps)}개(A·B 각 {arms['A']}개), LLM 약 {len(steps) * CALLS_PER_QUESTION:.0f}회, JEV {len(steps)}회. "
                          f"예상 비용 약 ${estimate:.2f}(캐시를 한 번도 못 읽을 때), "
                          f"어림 비용 상한 ${o['max_usd']:.2f}(마지막 질문과 하위 에이전트 호출만큼 넘을 수 있다)")
        if not o["live"]:
            self.stdout.write("dry-run: 모델을 부르지 않았다. 실제로 재려면 --live 를 붙인다")
            return
        self.run_live(steps, o)

    def run_live(self, steps, o):
        from llm.service import langfuse_tracing
        from llm.v2.agent.chain import get_graph
        graph, run = get_graph(), o["run"] or f"prompt-cache-ab-{datetime.now():%m%d-%H%M%S}"
        rows, spent, largest, stopped = [], 0.0, 0.0, False
        OUT.mkdir(parents=True, exist_ok=True)
        path = OUT / f"{run}.jsonl"
        with path.open("x", encoding="utf-8") as out:
            def save(record):
                out.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                out.flush()

            save({"meta": {"run": run, "llm_model": os.getenv("LLM_MODEL") or "gpt-6-luna", "repeat": o["repeat"],
                           "max_usd": o["max_usd"], "started": datetime.now().isoformat(timespec="seconds")}})
            for label, context, expected, new in steps:
                arm = label["arm"]
                reserve = max(upper(arm, MAIN_MODEL_CALL_BUDGET), largest)  # 지금까지 질문 하나에 쓴 최대 비용 이상
                if spent + reserve > o["max_usd"]:
                    stopped = True
                    break
                if new:
                    history = []
                handler, config = langfuse_tracing.callback_config()
                if handler:
                    config["metadata"].update(langfuse_session_id=run, langfuse_tags=[
                        *config["metadata"]["langfuse_tags"], *(f"{key}:{label[key]}" for key in ("arm", "repeat", "scenario"))])
                row = dict(label)
                try:
                    with patch.dict(os.environ, {"PROMPT_CACHE_STABLE_PREFIX": SWITCH[arm]}):
                        turn, added = run_turn(graph, history, label["question"], context, config)
                    history += added
                    row.update(measured(turn, expected))
                    spent += row["cost_usd"] + JEV_USD
                    largest = max(largest, row["cost_usd"] + JEV_USD)
                except Exception as exc:  # 실패한 질문도 남긴다. 쓴 비용을 모르므로 상한에는 예약액을 센다
                    row["error"] = f"{type(exc).__name__}: {exc}"[:500]
                    spent += reserve
                row["trace_id"] = getattr(handler, "last_trace_id", None)
                rows.append(row)
                save(row)
        if langfuse_tracing.configured():
            langfuse_tracing.client().flush()
        self.show(rows)
        self.stdout.write(f"결과 {path}, Langfuse 요약은 --read {run}")
        if stopped:
            raise CommandError(f"비용 상한 ${o['max_usd']}에서 멈췄다: {len(rows)}/{len(steps)}개 실행")

    def show(self, rows):
        self.stdout.write("| 시나리오 | 방식 | 반복 | 질문 | 오류 | 비용($) | 입력 토큰 | 첫 호출 캐시 토큰 | 첫 호출이 캐시를 읽은 질문 | 응답 중앙값(초) | 도구 정확 | 거절·오류 호출 |\n"
                          "|---|---|---|---|---|---|---|---|---|---|---|---|")
        for scenario, name in NAMES.items():
            for arm in SWITCH:
                group = [r for r in rows if (r["scenario"], r["arm"]) == (scenario, arm)]
                for repeat in [*sorted({r["repeat"] for r in group}), *(["합계"] if group else [])]:
                    picked = [r for r in group if repeat in (r["repeat"], "합계")]
                    done = [r for r in picked if not r.get("error")]
                    graded = [r["tool_ok"] for r in done if r["tool_ok"] is not None]
                    median = round(statistics.median(r["latency_s"] for r in done), 1) if done else "-"
                    accuracy = f"{sum(graded)}/{len(graded)}" if graded else "-"
                    rejected = sum(t["status"] == "error" for r in done for t in r["tools"]) if graded else "-"
                    self.stdout.write(
                        f"| {name} | {arm} | {repeat} | {len(picked)} | {len(picked) - len(done)} | {total(picked, 'cost_usd', '.6f')} "
                        f"| {total(picked, 'input_tokens', ',')} | {sum(r['first_cached'] for r in done):,.0f} "
                        f"| {sum(r['first_cached'] > 0 for r in done)} | {median} | {accuracy} | {rejected} |")
