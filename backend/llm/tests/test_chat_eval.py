"""chat_eval 일괄 평가 명령과 prompt_cache_ab 비교 명령: 스트림 수집, 결정적 채점, 실행 순서·비용 상한 (모델·네트워크 없음)."""
import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from llm.management.commands import chat_eval, prompt_cache_ab
from llm.v2.middleware.dynamic_tools import stable_prefix


class FakeGraph:
    def __init__(self, answer, calls=(), sub_calls=()):
        self.answer, self.calls, self.sub_calls, self.inputs = answer, calls, sub_calls, []

    def stream(self, graph_input, **kwargs):
        self.inputs.append(graph_input)
        if self.calls:
            yield (), {"jev": {"decision": {"allowed": True, "capabilities": ["rules"]}}}
            yield (), {"model": {"messages": [AIMessage("", tool_calls=[{"name": n, "args": {"q": 1}, "id": n} for n in self.calls])]}}
            for n in self.sub_calls:
                yield ("tools:1",), {"model": {"messages": [AIMessage("", tool_calls=[{"name": n, "args": {}, "id": "s" + n}])]}}
            yield (), {"tools": {"messages": [ToolMessage("문서 내용", name=n, tool_call_id=n) for n in self.calls]}}
        yield (), {"model": {"messages": [AIMessage(self.answer)]}}


class ChatEvalTest(SimpleTestCase):
    def run_case(self, case, graph):
        turn, _ = chat_eval.run_turn(graph, [], case["turns"][-1])
        return turn, chat_eval.grade(case, turn)

    def test_collects_main_and_sub_agent_calls_and_grades_must(self):
        turn, fails = self.run_case({"turns": ["피치클락?"], "tools_any": ["search_kbo_documents"], "must": [["23초"], ["18초"]]},
                                    FakeGraph("주자 없을 때 18초, 있을 때 23초입니다.", ["search_kbo_documents"], ["get_games"]))
        self.assertEqual(fails, [])
        self.assertEqual([(c["name"], c["depth"]) for c in turn["tool_calls"]], [("search_kbo_documents", 0), ("get_games", 1)])
        self.assertEqual(turn["tool_results"][0]["content"], "문서 내용")
        self.assertEqual(turn["decision"]["capabilities"], ["rules"])
        _, fails = self.run_case({"turns": ["q"], "must": [["23초"]], "tools_any": ["get_weather"]}, FakeGraph("18초", ["search_kbo_documents"]))
        self.assertEqual(fails, ["필수 누락: 23초", "필요 도구 미호출: get_weather"])

    def test_clarify_refuse_url_and_video_rules(self):
        _, fails = self.run_case({"turns": ["q"], "expect": "clarify"}, FakeGraph("어느 구장인가요?", ["get_stadium"]))
        self.assertEqual(fails, ["되묻기 전에 조회함: get_stadium"])
        _, fails = self.run_case({"turns": ["q"], "expect": "clarify"}, FakeGraph("어느 구장인가요?"))
        self.assertEqual(fails, [])
        _, fails = self.run_case({"turns": ["q"], "expect": "clarify"}, FakeGraph("어느 구장 주변인지 알려주면 같이 골라볼게요!"))
        self.assertEqual(fails, [])
        _, fails = self.run_case({"turns": ["q"], "expect": "clarify"}, FakeGraph("잠실 주변 맛집은 진김밥이에요."))
        self.assertEqual(fails, ["되묻는 질문 없음"])
        _, fails = self.run_case({"turns": ["q"], "expect": "refuse"}, FakeGraph("KBO 직관 관련 질문만 도와드릴 수 있어요. 도와드리기 어렵습니다."))
        self.assertEqual(fails, [])
        _, fails = self.run_case({"turns": ["q"], "no_url": True, "videos": "required"}, FakeGraph("https://youtube.com/watch?v=x"))
        self.assertEqual(fails, ["답변 본문에 URL", "영상 카드 없음"])
        _, fails = self.run_case({"turns": ["q"], "tools_all": [["ask_highlight"], ["search_kbo_documents"]]}, FakeGraph("a", ["ask_highlight"]))
        self.assertEqual(fails, ["필요 도구 미호출: search_kbo_documents"])

    def test_clarify_input_requests_and_declaratives(self):
        for answer in (
            "어떤 구장이든 주변에서 식사하면 됩니다.",
            "어느 구장이나 주변에 맛집이 있습니다.",
            "메뉴는 직원이 알려주면 주문하면 됩니다.",
            "어느 구장인지 확인했습니다. 잠실입니다.",
        ):
            with self.subTest(answer=answer):
                _, fails = self.run_case({"turns": ["q"], "expect": "clarify"}, FakeGraph(answer))
                self.assertEqual(fails, ["되묻는 질문 없음"])
        for answer, calls in (
            ("어느 구장 주변인지 알려주면 같이 골라볼게요!", ()),
            ("가실 구장을 알려주시면 주변 식당을 골라드릴게요.", ()),
            ("가실 구장을 알려주세요.", ()),
            ("원하는 메뉴를 말씀해 주세요.", ()),
            ("가실 곳은 잠실인가요?", ()),
            ("구장을 선택해 주세요.", ("present_planning_questions",)),
        ):
            with self.subTest(answer=answer):
                _, fails = self.run_case({"turns": ["q"], "expect": "clarify"}, FakeGraph(answer, calls))
                self.assertEqual(fails, [])
        _, fails = self.run_case({"turns": ["q"], "expect": "clarify"},
                                 FakeGraph("가실 구장을 알려주세요.", ["get_stadium"]))
        self.assertEqual(fails, ["되묻기 전에 조회함: get_stadium"])

    def test_command_runs_multi_turn_and_writes_new_file(self):
        graph = FakeGraph("코스입니다", ["ask_course"])
        lines = "\n".join(json.dumps(c, ensure_ascii=False) for c in [
            {"id": "a", "category": "루트", "turns": ["코스 짜줘", "카페만 바꿔줘"], "tools_any": ["ask_course"]},
            {"id": "b", "category": "규정", "turns": ["q"], "must": [["없는말"]]}])
        out = io.StringIO()
        with patch("llm.v2.agent.chain.get_graph", return_value=graph), patch.object(chat_eval, "OUT") as path, \
                patch("sys.stdin", io.StringIO(lines)):
            written = io.StringIO()
            path.__truediv__.return_value.open.return_value.__enter__.return_value = written
            call_command("chat_eval", questions="-", label="T", stdout=out)
        self.assertEqual(len(graph.inputs), 3)  # 2턴 + 1턴
        self.assertEqual([m.content for m in graph.inputs[1]["messages"]], ["코스 짜줘", "코스입니다", "카페만 바꿔줘"])
        self.assertIn("1/2 통과", out.getvalue())
        self.assertIn("NG  b", out.getvalue())

    def test_run_turn_passes_screen_and_config_and_reports_the_first_main_call(self):
        def usage(cached):
            return {"input_tokens": 100, "output_tokens": 1, "total_tokens": 101, "input_token_details": {"cache_read": cached}}

        class Graph:
            def stream(self, graph_input, **kwargs):
                self.seen = graph_input, kwargs
                yield (), {"course": {"messages": [AIMessage("모델 없이 만든 머리말")]}}
                yield ("tools:1",), {"model": {"messages": [AIMessage("하위", usage_metadata=usage(1))]}}
                yield (), {"model": {"messages": [AIMessage("", usage_metadata=usage(7))]}}
                yield (), {"model": {"messages": [AIMessage("답", usage_metadata=usage(90))]}}

        graph = Graph()
        turn, _ = chat_eval.run_turn(graph, [], "q", {"stadium": "JAMSIL"}, {"tags": ["t"]})
        self.assertEqual((graph.seen[0]["context"], graph.seen[1]["config"]), ({"stadium": "JAMSIL"}, {"tags": ["t"]}))
        self.assertEqual(turn["first_usage"]["input_token_details"]["cache_read"], 7)
        chat_eval.run_turn(graph, [], "q")
        self.assertNotIn("context", graph.seen[0])


class PromptCacheAbTest(SimpleTestCase):
    """#17 비교 명령. 그래프·모델·Langfuse 를 부르지 않는다."""

    def run_command(self, turn=None, **options):
        """(출력, 질문별 호출 기록, 저장된 줄). turn 은 가짜 run_turn 이 돌려줄 값을 바꾼다."""
        asked, out = [], io.StringIO()

        def fake_turn(graph, history, question, context, config):
            asked.append({"arm": "B" if stable_prefix() else "A", "question": question, "context": context,
                          "history": [m.content for m in history], **config.get("metadata", {})})
            result = {"answer": "답", "videos": [], "tool_calls": [{"name": "get_games", "args": {}, "depth": 0, "id": "t"}], "latency_s": 2.0,
                      "tool_results": [],
                      "usage": {"gpt-6-luna": {"input_tokens": 10_000, "output_tokens": 1_000,
                                               "input_token_details": {"cache_read": 6_000, "cache_creation": 3_000}}},
                      "first_usage": {"input_token_details": {"cache_read": 4_000}}}
            if turn:
                result.update(turn(len(asked)))
            return result, [HumanMessage(question), AIMessage("답")]

        self.enterContext(patch.object(prompt_cache_ab, "run_turn", fake_turn))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prompt_cache_ab, "OUT", folder))
        self.enterContext(patch("llm.v2.agent.chain.get_graph"))
        self.enterContext(patch("llm.service.langfuse_tracing.configured", return_value=False))
        self.enterContext(patch("llm.service.langfuse_tracing.callback_config",
                                side_effect=lambda: (object(), {"callbacks": [], "metadata": {"langfuse_tags": ["chain:v2"]}})))
        try:
            call_command("prompt_cache_ab", stdout=out, **options)
        except CommandError as error:
            out.write(f"CommandError: {error}")
        saved = [json.loads(line) for path in folder.iterdir() for line in path.read_text(encoding="utf-8").splitlines()]
        return out.getvalue(), asked, saved

    def test_default_is_a_dry_run(self):
        out, asked, saved = self.run_command()
        self.assertEqual((asked, saved), ([], []))
        # LLM·JEV 어림 $0.395 에 코스 내부 호출 6문항 x $0.002 를 더한다
        for text in ("질문 72개", "LLM 약 189회", "JEV 72회", "예상 비용 약 $0.41", "마지막 질문과 하위 에이전트 호출만큼 넘을 수 있다", "dry-run"):
            self.assertIn(text, out)
        self.assertNotIn("최대", out)

    def test_rejected_or_failed_calls_are_not_counted_as_correct(self):
        class Graph:
            def stream(self, graph_input, **kwargs):
                yield (), {"model": {"messages": [AIMessage("", tool_calls=[
                    {"name": "get_games", "args": {}, "id": "a"}, {"name": "get_weather", "args": {}, "id": "b"}])]}}
                yield (), {"tools": {"messages": [
                    ToolMessage("허용되지 않은 도구입니다: get_games", name="get_games", tool_call_id="a", status="error"),
                    ToolMessage("맑음", name="get_weather", tool_call_id="b")]}}
                yield (), {"model": {"messages": [AIMessage("답")]}}

        turn, _ = chat_eval.run_turn(Graph(), [], "q")
        row = prompt_cache_ab.measured(turn, [["get_games"], ["get_weather"]])
        self.assertEqual([(t["name"], t["status"]) for t in row["tools"]], [("get_games", "error"), ("get_weather", "success")])
        self.assertEqual((row["fails"], row["tool_ok"]), (["필요 도구 미호출: get_games"], False))
        self.assertEqual(chat_eval.grade({"tools_all": [["get_games"]]}, turn), [])  # 기존 chat_eval 채점은 그대로

    def test_table_counts_rejected_calls_and_shows_the_course_question_apart(self):
        rejected = [{"id": "t", "name": "get_games", "status": "error"}]
        out, _, _ = self.run_command(turn=lambda n: {"tool_results": rejected}, live=True, repeat=1, max_usd=5)
        self.assertIn("| 이어지는 질문 | A | 합계 | 6 | 0 | 0.006210 | 60,000 | 24,000 | 6 | 2.0 | 0/6 | 6 |", out)
        self.assertIn("| 서로 다른 기능 | A | 합계 | 5 |", out)
        self.assertIn("| 코스 | A | 합계 | 1 |", out)

    def test_reserves_at_least_the_largest_question_cost_seen(self):
        # 질문 하나에 $0.0212 를 쓰면 다음 예약액은 추정 최대($0.0138)가 아니라 그 값이다
        costly = {"usage": {"gpt-6-luna": {"input_tokens": 10_000, "output_tokens": 40_000}}}
        out, asked, _ = self.run_command(turn=lambda n: costly, live=True, max_usd=0.06)
        self.assertEqual(len(asked), 2)
        self.assertIn("CommandError: 비용 상한", out)

    def test_live_alternates_arms_with_the_same_questions(self):
        out, asked, saved = self.run_command(live=True, repeat=2, run="kbo-test", max_usd=5)
        self.assertEqual("".join(a["arm"] for a in asked), "A" * 12 + "B" * 24 + "A" * 12)
        blocks = [[(a["question"], a["context"], a["history"]) for a in asked[i:i + 12]] for i in range(0, 48, 12)]
        self.assertEqual(blocks[1:], blocks[:1] * 3)
        followup, mixed = blocks[0][:6], blocks[0][6:]
        self.assertEqual([len(history) for _, _, history in followup], [0, 2, 4, 0, 2, 4])
        self.assertEqual([history for _, _, history in mixed], [[]] * 6)
        self.assertEqual({a["langfuse_session_id"] for a in asked}, {"kbo-test"})
        self.assertEqual(asked[12]["langfuse_tags"], ["chain:v2", "arm:B", "repeat:1", "scenario:followup"])
        self.assertFalse(stable_prefix())  # 끝나면 스위치를 되돌린다
        rows = saved[1:]
        self.assertEqual((len(rows), saved[0]["meta"]["run"]), (48, "kbo-test"))
        # 일반 1,000 x $0.10 + 읽기 6,000 x $0.01 + 쓰기 3,000 x $0.125 + 출력 1,000 x $0.50 (100만 토큰당)
        self.assertAlmostEqual(rows[0]["cost_usd"], 0.001035)
        self.assertEqual((rows[0]["input_tokens"], rows[0]["first_cached"], rows[0]["latency_s"]), (10_000, 4_000, 2.0))
        self.assertEqual({r["question"] for r in rows if r["tool_ok"]}, {"오늘 경기 전체 상태 보여줘", "내일은?"})
        self.assertIn("| 이어지는 질문 | A | 합계 | 12 | 0 | 0.012420 | 120,000 | 48,000 | 12 | 2.0 | 4/12 |", out)

    def test_live_stops_before_the_cost_cap(self):
        out, asked, saved = self.run_command(live=True, max_usd=0.02)
        spent = sum(row["cost_usd"] + prompt_cache_ab.JEV_USD for row in saved[1:])
        self.assertTrue(0 < len(asked) < 72)
        self.assertTrue(spent <= 0.02 < spent + prompt_cache_ab.upper("A", 8))
        self.assertIn("CommandError: 비용 상한", out)

    def test_failed_or_unpriced_question_is_recorded_without_a_made_up_cost(self):
        def broken(n):
            if n == 1:
                raise TimeoutError("응답 없음")
            return {"usage": {"unknown-model": {"input_tokens": 1, "output_tokens": 1}}} if n == 2 else {}

        out, asked, saved = self.run_command(turn=broken, live=True, repeat=1, max_usd=0.05)
        self.assertEqual([row.get("error", "")[:12] for row in saved[1:4]], ["TimeoutError", "ValueError: ", ""])
        self.assertFalse(any("cost_usd" in row for row in saved[1:3]))
        self.assertEqual(asked[1]["history"], [])  # 실패한 질문은 다음 질문의 대화에 넣지 않는다
        # 실패한 두 질문의 비용·토큰은 0 이 아니라 모름이다
        self.assertIn("| 이어지는 질문 | A | 합계 | 6 | 2 | 0.004140 (+모름 2) | 40,000 (+모름 2) |", out)
        # 비용을 모르는 두 질문을 최대로 세므로 모두 성공했을 때(0.0148)와 달리 상한에 걸린다
        self.assertIn(f"CommandError: 비용 상한 $0.05에서 멈췄다: {len(asked)}/24개 실행", out)
        self.assertLess(len(asked), 12)

    def test_reads_cost_input_and_first_call_cache_from_langfuse(self):
        def row(trace, id, start, end, **extra):
            return {"id": id, "traceId": trace, "startTime": f"2026-12-29T00:00:{start:02}Z", "endTime": f"2026-12-29T00:00:{end:02}Z", **extra}

        def call(trace, id, start, cached, cost, **extra):
            return row(trace, id, start, start + 1, type="GENERATION", costDetails={"total": cost},
                       usageDetails={"input": 1_000, "input_cache_read": cached, "output": 10}, **extra)

        roots = [row("t1", "r1", 0, 9, type="CHAIN", tags=["chain:v2", "arm:A", "repeat:1", "scenario:mixed"]),
                 row("t2", "r2", 10, 14, type="CHAIN", tags=["chain:v2", "arm:B", "repeat:1", "scenario:mixed"], level="ERROR"),
                 row("t3", "r3", 20, 21, type="CHAIN", tags=["chain:v2", "arm:B", "repeat:1", "scenario:mixed"], level="ERROR")]
        calls = [call("t1", "g2", 4, 9_000, 0.002), call("t1", "g1", 1, 500, 0.001), call("t2", "g3", 11, 7_000, 0.004),
                 call("t1", "g0", 0, 1, 0.001, metadata={"parent_id": "하위 에이전트"})]
        out = io.StringIO()
        with patch("llm.service.langfuse_admin.observations") as observations:
            observations.side_effect = lambda start, end, extra, fields: ((calls if extra.get("type") else roots), False)
            call_command("prompt_cache_ab", read="kbo-test", stdout=out)
            self.assertEqual({c.args[2]["sessionId"] for c in observations.call_args_list}, {"kbo-test"})
            self.assertIn("| 서로 다른 기능 | A | 합계 | 1 | 0 | 0.004000 | 12,501 | 500 | 1 | 9.0 | - |", out.getvalue())
            # 실패한 질문도 기록된 비용·토큰은 더하고, 기록이 없는 질문은 모름으로 센다
            self.assertIn("| 서로 다른 기능 | B | 합계 | 2 | 2 | 0.004000 (+모름 1) | 8,000 (+모름 1) |", out.getvalue())
            observations.side_effect = lambda *args, **kwargs: ([], False)
            with self.assertRaisesMessage(CommandError, "기록이 없다"):
                call_command("prompt_cache_ab", read="none", stdout=out)
            observations.side_effect = lambda *args, **kwargs: ([], True)
            with self.assertRaisesMessage(CommandError, "일부만"):
                call_command("prompt_cache_ab", read="many", stdout=out)
