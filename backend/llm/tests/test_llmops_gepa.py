"""llmops_gepa: 검수한 대화로 질문 분류 문구를 다듬는 명령. 실제 gepa 패키지와 가짜 분류기·reflection 모델, 외부 호출 0회."""
import json
import os
import random
import sys
import tempfile
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase
from langchain_core.messages import AIMessage

from llm.management.commands import llmops_gepa as cmd
from llm.v2.middleware import jev_guidelines as jev

FIXED = "[고침]"
KEYWORDS = {"parking_transport": "주차", "schedule": "일정", "weather": "날씨"}
TOPICS = [("주차", ["parking_transport"]), ("일정", ["schedule"]), ("날씨", ["weather"]), ("안녕", [])]
HANGUL = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허"


class FakeJev:
    """질문에 단어가 있으면 그 기능을 고른다. 주차만은 지침에 [고침] 이 있어야 고른다(현재 문구의 누락)."""
    model = "fake-jev"

    def __init__(self, fail=lambda n: False, usage=1000):
        self.payloads, self.fail, self.usage = [], fail, usage

    def invoke(self, payload):
        self.payloads.append(payload)
        if self.fail(len(self.payloads)):
            raise ConnectionError("fake provider error")
        question = payload["state"].rsplit("\n", 1)[-1]
        nouls = {}
        for name in jev.CAPABILITIES:
            hit = KEYWORDS.get(name, "\0") in question and (
                name != "parking_transport" or FIXED in payload["questions"][name].instructions)
            nouls[name] = SimpleNamespace(noul=0.9 if hit else 0.1)
        return SimpleNamespace(
            choices={"guard": SimpleNamespace(choice="PASS"), "course_request": SimpleNamespace(choice="NONE")},
            nouls=nouls, usage=SimpleNamespace(input_tokens=self.usage, output_tokens=0))


class FakeReflector:
    def __init__(self, text=f"```\n{FIXED} 주차를 물었는가\n```", fail=lambda n: False):
        self.prompts, self.text, self.fail = [], text, fail

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if self.fail(len(self.prompts)):
            raise ConnectionError("sk-provider-echo")
        # Responses API 처럼 블록 목록인 실제 메시지를 돌려줘 운영 코드의 .text 접근까지 시험한다
        return AIMessage(content=[{"type": "reasoning", "summary": []}, {"type": "text", "text": self.text}],
                         usage_metadata={"input_tokens": 100, "output_tokens": 100, "total_tokens": 200})


class FakeLangfuse:
    """데이터셋 목록과 실험 기록만 흉내낸다. run_experiment 는 SDK 처럼 문항마다 task 와 evaluator 를 부른다."""

    def __init__(self, items, fail_experiment=False):
        self.items = [SimpleNamespace(status="ACTIVE", dataset_id="ds-1", **item) for item in items]
        self.listed, self.runs, self.fail_experiment = [], [], fail_experiment
        self.api = SimpleNamespace(dataset_items=SimpleNamespace(list=self.list_items))

    def list_items(self, dataset_name, page, limit):
        self.listed.append(dataset_name)
        return SimpleNamespace(data=self.items, meta=SimpleNamespace(total_pages=1, cursor=None))

    def run_experiment(self, *, name, run_name, data, task, evaluators, max_concurrency, metadata):
        if self.fail_experiment:
            raise ConnectionError("langfuse down")
        results = []
        for item in data:
            output = task(item=item)
            scores = [evaluate(input=item.input, output=output, expected_output=item.expected_output,
                               metadata=item.metadata) for evaluate in evaluators]
            results.append(SimpleNamespace(item=item, output=output, evaluations=scores))
        self.runs.append((name, run_name, results))
        return SimpleNamespace(item_results=results)

    def patches(self):
        return (patch.object(cmd.langfuse_tracing, "configured", return_value=True),
                patch.object(cmd.langfuse_admin, "configured", return_value=True),
                patch.object(cmd.langfuse_tracing, "client", return_value=self))


def rows(split, count, source="user-review", tag="", topics=TOPICS):
    rng = random.Random(f"{split}{tag}")
    out = []
    for n in range(count):
        word, capabilities = topics[n % len(topics)]
        question = f"{word} " + "".join(rng.choice(HANGUL) for _ in range(18))
        out.append(row(f"{split}{tag}-{n:03}", question, split, capabilities, source))
    return out


def row(item_id, question, split, capabilities=(), source="user-review", history=()):
    return {
        "id": item_id, "input": {"question": question, "history": [{"role": r, "content": c} for r, c in history]},
        "expected_output": {"guard": "PASS", "capabilities": list(capabilities), "course_request": "NONE"},
        "metadata": {"split": split, **({"source": source} if source else {})},
    }


class GepaCommandTests(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.ledger = self.dir / "used.json"
        keys = patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-only", "OPENAI_API_KEY": "test-only"})
        keys.start()
        self.addCleanup(keys.stop)
        self.jev, self.reflector = FakeJev(), FakeReflector()
        self.use(self.jev, self.reflector)

    def use(self, classifier, reflector):
        for target, value in ((patch.object(jev, "_client", return_value=classifier), classifier),
                              (patch.object(cmd, "_reflection_client", return_value=reflector), reflector)):
            target.start()
            self.addCleanup(target.stop)

    def write(self, items, name="items.json"):
        path = self.dir / name
        path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        return path

    def call(self, items, *extra, output="out.json", run=True):
        stdout = StringIO()
        args = ["--input", str(self.write(items)), "--ledger", str(self.ledger),
                "--min-train", "8", "--min-test", "4", *extra]
        if run:
            args += ["--run", "--output", str(self.dir / output)]
            if "--max-cost" not in extra:
                args += ["--max-cost", "1"]
        try:
            call_command("llmops_gepa", *args, stdout=stdout, stderr=stdout)
        finally:
            self.output_text = stdout.getvalue()
        return self.output_text

    def report(self, name="out.json"):
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def data(self):
        return [*rows("train", 12), *rows("test", 4), *rows("test", 2, source="synthetic", tag="s"),
                *rows("test", 2, source=None, tag="u")]

    def test_classify_uses_new_wording_only_when_it_is_passed(self):
        custom = {**jev.CAPABILITY_INSTRUCTIONS, "weather": "새 날씨 기준"}
        original = dict(jev.CAPABILITY_INSTRUCTIONS)
        jev.classify("날씨 어때")
        jev.classify("날씨 어때", capability_instructions=custom)
        default, changed = self.jev.payloads
        self.assertEqual({n: default["questions"][n].instructions for n in jev.CAPABILITIES}, original)
        self.assertEqual(changed["questions"]["weather"].instructions, "새 날씨 기준")
        self.assertEqual(jev.CAPABILITY_INSTRUCTIONS, original)

    def test_similar_questions_share_a_side_and_split_is_deterministic(self):
        items = [*rows("train", 20), row("a", "잠실 주차장 어디예요?", "train"), row("b", "잠실 주차장 어디에요", "train")]
        improve, select = cmd.split_train(cmd.parse_items(items))
        sides = {item["id"]: side for side, group in (("improve", improve), ("select", select)) for item in group}
        self.assertEqual(sides["a"], sides["b"])
        self.assertEqual(sorted(sides), sorted(item["id"] for item in items))
        self.assertTrue(improve and select)
        self.assertLessEqual(abs(len(improve) - len(select)), 2)
        shuffled = items[:]
        random.Random(3).shuffle(shuffled)
        again = cmd.split_train(cmd.parse_items(shuffled))
        self.assertEqual([[i["id"] for i in side] for side in again], [[i["id"] for i in side] for side in (improve, select)])

    def test_same_or_similar_question_across_train_and_test_is_refused(self):
        items = [*self.data(), row("train-x", "잠실 주차장 어디예요?", "train"), row("test-x", "잠실 주차장 어디에요!!", "test")]
        for extra in ({"run": True}, {"run": False}):
            with self.assertRaisesMessage(CommandError, "train-x"):
                self.call(items, **extra)
        self.assertEqual(self.jev.payloads, [])

    def test_a_question_in_the_other_sides_earlier_turns_is_refused_but_shared_small_talk_is_not(self):
        asked, followup = "잠실 주차장 어디예요?", "그럼 거기 요금은 얼마예요?"
        turns = [("human", asked), ("ai", "종합운동장 주차장이에요.")]
        for first, second, pair in (("test", "train", "talk-2 ~ talk-1"), ("train", "test", "talk-1 ~ talk-2")):
            items = [*self.data(), row("talk-1", asked, first), row("talk-2", followup, second, history=turns)]
            for run in (True, False):
                with self.assertRaisesMessage(CommandError, pair):
                    self.call(items, run=run)
        small_talk = [("human", "네"), ("human", "고마워")]
        self.call([*self.data(), row("a", "사직 날씨 알려줘", "train", history=small_talk),
                   row("b", "문학 경기 시작 시각", "test", history=small_talk)], run=False)
        self.assertEqual(self.jev.payloads, [])

    def test_split_keeps_a_question_and_its_followup_on_one_side(self):
        first, later, others = rows("train", 6, tag="f"), rows("train", 6, tag="l"), rows("train", 12)
        for earlier, followup in zip(first, later):
            followup["input"]["history"] = [{"role": "human", "content": earlier["input"]["question"]}]
        for item in others:  # 앞 대화끼리만 겹치는 말로는 묶지 않는다
            item["input"]["history"] = [{"role": "human", "content": "고마워"}]
        improve, select = cmd.split_train(cmd.parse_items([*first, *later, *others]))
        chosen = {item["id"] for item in select}
        self.assertEqual([a["id"] in chosen for a in first], [b["id"] in chosen for b in later])
        self.assertTrue(improve and select)

    def test_too_few_items_never_calls_a_model(self):
        items = [*rows("train", 8), *rows("test", 4)]
        for extra, short in ((("--min-train", "9"), "학습용"), (("--min-test", "5"), "시험용")):
            with self.assertRaisesMessage(CommandError, short):
                self.call(items, *extra)
        stdout = StringIO()
        with self.assertRaisesMessage(CommandError, "60"):  # 옵션 없이는 이슈 추천값 60/60
            call_command("llmops_gepa", "--input", str(self.write(items)), "--ledger", str(self.ledger), stdout=stdout)
        self.assertIn("사용자 미확정, 이슈 추천값", stdout.getvalue())
        self.assertEqual(self.jev.payloads, [])

    def test_a_test_item_inside_optimization_fails_before_any_call(self):
        items = cmd.parse_items([*rows("train", 4), *rows("test", 1)])
        train, test = [i for i in items if i["split"] == "train"], [i for i in items if i["split"] == "test"]
        run = cmd.Run(1.0)
        with self.assertRaisesMessage(RuntimeError, "시험용"):
            cmd.ClassifierAdapter(run).evaluate(test, jev.CAPABILITY_INSTRUCTIONS)
        for improve, select in ((train, test), ([*train, *test], train)):
            with self.assertRaisesMessage(RuntimeError, "시험용"):
                cmd.optimize_instructions(improve, select, run, self.reflector, 50, lambda message: None)
        self.assertEqual(self.jev.payloads, [])

    def test_dry_run_counts_calls_and_cost_without_any_model(self):
        with patch.object(jev, "_client", side_effect=AssertionError("dry-run 이 분류 모델을 불렀다")):
            text = self.call(self.data(), run=False)
        for expected in ("dry-run", "학습용 12", "시험용 8", "실제 대화", "새로 만든 질문", "미상", "$"):
            self.assertIn(expected, text)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["items.json"])

    def test_end_to_end_exports_wording_compares_by_source_and_records_test_items(self):
        original = dict(jev.CAPABILITY_INSTRUCTIONS)
        self.call(self.data())
        report = self.report()
        self.assertEqual(report["status"], "ok")
        self.assertIn(FIXED, report["capability_instructions"]["parking_transport"])
        self.assertEqual(report["optimization"]["changed"], ["parking_transport"])
        self.assertEqual(jev.CAPABILITY_INSTRUCTIONS, original)
        self.assertTrue(self.reflector.prompts)
        comparison = report["comparison"]
        self.assertEqual(set(comparison), {"전체", "실제 대화", "새로 만든 질문", "미상"})
        overall = comparison["전체"]
        self.assertEqual(overall["items"], 8)
        self.assertEqual(overall["current"]["median"], {"exact": 5, "missed": 3, "extra": 0, "guard": 8, "course_request": 8, "failed": 0})
        self.assertEqual(overall["new"]["median"], {"exact": 8, "missed": 0, "extra": 0, "guard": 8, "course_request": 8, "failed": 0})
        self.assertEqual(len(overall["new"]["runs"]), 3)
        self.assertEqual([comparison[name]["items"] for name in ("실제 대화", "새로 만든 질문", "미상")], [4, 2, 2])
        used = json.loads(self.ledger.read_text(encoding="utf-8"))["used"]
        self.assertEqual(sorted(entry["id"] for entry in used), sorted(r["id"] for r in self.data() if r["metadata"]["split"] == "test"))
        self.assertNotIn(rows("test", 1)[0]["input"]["question"], self.ledger.read_text(encoding="utf-8"))

        # 다음 실행: 같은 시험 문항(다른 id 로 다시 저장한 같은 질문 포함)은 거부한다
        calls = len(self.jev.payloads)
        renamed = [dict(r, id="again-" + r["id"]) for r in self.data() if r["metadata"]["split"] == "test"]
        for items in (self.data(), [*rows("train", 12), *renamed]):
            with self.assertRaisesMessage(CommandError, "이미 비교에 쓴"):
                self.call(items, output="second.json")
        self.assertEqual(len(self.jev.payloads), calls)

    def test_no_better_wording_leaves_test_items_unused(self):
        self.use(self.jev, FakeReflector("```\n아무거나\n```"))
        self.call(self.data())
        report = self.report()
        self.assertEqual(report["status"], "no_change")
        self.assertIsNone(report["comparison"])
        self.assertEqual(report["capability_instructions"], jev.CAPABILITY_INSTRUCTIONS)
        self.assertFalse(self.ledger.exists())
        asked = {payload["state"].rsplit("\n", 1)[-1] for payload in self.jev.payloads}
        self.assertFalse(asked & {r["input"]["question"] for r in self.data() if r["metadata"]["split"] == "test"})

    def other_run_records(self, item_id):
        """개선하는 동안 다른 실행이 시험 문항 기록을 남긴 것처럼 만든다."""
        def write(n):
            entry = {"id": item_id, "question_sha256": "0" * 64}
            self.ledger.write_text(json.dumps({"used": [entry]}), encoding="utf-8")
            return False

        self.use(self.jev, FakeReflector(fail=write))

    def used_ids(self):
        return [entry["id"] for entry in json.loads(self.ledger.read_text(encoding="utf-8"))["used"]]

    def test_records_left_by_another_run_meanwhile_are_kept(self):
        self.other_run_records("elsewhere")
        self.call(self.data())
        self.assertIn("elsewhere", self.used_ids())
        self.assertEqual(len(self.used_ids()), 9)  # 시험용 8개 + 다른 실행의 1개

    def test_test_item_recorded_by_another_run_meanwhile_is_not_compared(self):
        self.other_run_records(rows("test", 1)[0]["id"])
        with self.assertRaisesMessage(CommandError, "그사이"):
            self.call(self.data())
        report = self.report()
        self.assertEqual((report["status"], report["comparison"]), ("test_used", None))
        asked = {payload["state"].rsplit("\n", 1)[-1] for payload in self.jev.payloads}
        self.assertFalse(asked & {r["input"]["question"] for r in self.data() if r["metadata"]["split"] == "test"})
        self.assertEqual(self.used_ids(), [rows("test", 1)[0]["id"]])

    def test_perfect_selection_score_stops_the_search(self):
        items = [r for r in [*rows("train", 16), *rows("test", 8)] if "주차" not in r["input"]["question"]]
        self.call(items)  # 현재 문구가 선택용을 다 맞히면 더 나은 문구가 없으니 호출을 더 쓰지 않는다
        self.assertEqual(self.report()["status"], "no_change")
        self.assertEqual((len(self.jev.payloads), len(self.reflector.prompts)), (6, 0))
        self.assertLessEqual(self.output_text.count("Iteration"), 1)

    def test_cost_cap_stops_the_run_and_is_not_success(self):
        unknown = FakeJev(usage=None)  # usage 를 모르면 추정 상한을 비용으로 센다
        self.use(unknown, self.reflector)
        estimate = patch.object(cmd, "jev_estimate", return_value=1.0)
        estimate.start()
        self.addCleanup(estimate.stop)
        with self.assertRaisesMessage(CommandError, "비교"):
            self.call(self.data(), "--max-cost", "40")  # 비교 8×2×3=48 도 못 담는 상한
        self.assertEqual(unknown.payloads, [])

        # 개선 단계에서 상한에 닿고 더 나은 문구가 없으면 시험용은 읽지 않는다
        self.use(unknown, FakeReflector("```\n아무거나\n```"))
        with self.assertRaisesMessage(CommandError, "상한"):
            self.call(self.data(), "--max-cost", "70")
        report = self.report()
        self.assertEqual((report["status"], report["comparison"]), ("cost_cap", None))
        self.assertLessEqual(report["cost"]["spent_usd"], 70 - 48)
        self.assertFalse(self.ledger.exists())

        # 개선 단계가 상한까지 써도 비교 몫(48)은 남아 있고, 상한에 닿은 실행은 성공이 아니다
        self.use(unknown, FakeReflector())
        items = [*self.data(), *rows("train", 4, tag="r", topics=[("규정", ["rules"])])]  # 늘 틀려 만점이 안 된다
        calls = len(unknown.payloads)
        with self.assertRaisesMessage(CommandError, "상한"):
            self.call(items, "--max-cost", "100", output="second.json")
        report = self.report("second.json")
        self.assertEqual(report["status"], "cost_cap")
        self.assertEqual(report["comparison"]["전체"]["new"]["median"]["exact"], 8)
        self.assertLessEqual(report["cost"]["spent_usd"], 100)
        self.assertLessEqual(len(unknown.payloads) - calls, 100)

    def test_provider_failure_is_partial_and_repeated_failure_aborts(self):
        flaky = FakeJev(fail=lambda n: n in (1, 2))  # 첫 문항이 재시도까지 실패
        self.use(flaky, self.reflector)
        with self.assertRaisesMessage(CommandError, "실패"):
            self.call(self.data())
        report = self.report()
        self.assertEqual((report["status"], report["failed_items"]), ("partial_failure", 1))
        self.assertEqual(report["errors"], {"ConnectionError": 2})
        down = FakeJev(fail=lambda n: True)
        self.use(down, self.reflector)
        with self.assertRaisesMessage(CommandError, "연속"):
            self.call(self.data(), "--ledger", str(self.dir / "fresh.json"), output="down.json")
        self.assertEqual(len(down.payloads), 5)
        self.assertEqual(self.report("down.json")["status"], "aborted")
        self.assertFalse((self.dir / "fresh.json").exists())

    def test_gepa_retry_calls_no_model_after_five_consecutive_failures(self):
        # 선택용 4 + 첫 문항은 성공하고 다음 두 문항은 재시도까지 실패한 뒤, reflection 이 다섯 번째 실패다
        classifier, reflector = FakeJev(fail=lambda n: n > 5), FakeReflector(fail=lambda n: True)
        self.use(classifier, reflector)
        parking = [("주차", ["parking_transport"])]  # 현재 문구가 다 틀려 reflection 까지 간다
        with self.assertRaisesMessage(CommandError, "연속"):
            self.call([*rows("train", 8, topics=parking), *rows("test", 4)])
        self.assertEqual((len(classifier.payloads), len(reflector.prompts)), (9, 1))

    def test_empty_reflection_is_a_failure_not_an_empty_instruction(self):
        self.use(self.jev, FakeReflector("```\n```"))  # 추론에 출력 상한을 다 쓰면 빈 답이 올 수 있다
        with self.assertRaisesMessage(CommandError, "실패"):
            self.call(self.data())
        self.assertTrue(all(p["questions"][n].instructions for p in self.jev.payloads for n in jev.CAPABILITIES))
        self.assertGreater(self.report()["failed_reflections"], 0)
        self.assertFalse(self.ledger.exists())

    def test_bad_rows_are_named_without_their_text_and_no_test_items_is_refused(self):
        with self.assertRaisesMessage(CommandError, "#1") as raised:
            cmd.parse_items([rows("train", 1)[0], "비공개 질문 원문", {"id": "broken"}])
        self.assertNotIn("비공개", str(raised.exception))
        self.assertIn("broken", str(raised.exception))
        with self.assertRaisesMessage(CommandError, "시험용 문항이 없어요"):
            self.call(rows("train", 12), "--min-test", "0")
        self.assertEqual(self.jev.payloads, [])

    def test_missing_gepa_explains_installation_without_calls(self):
        with patch.dict(sys.modules, {"gepa": None}):
            with self.assertRaisesMessage(CommandError, "requirements-gepa.txt"):
                self.call(self.data())
        self.assertEqual(self.jev.payloads, [])

    def test_reads_the_reviewed_langfuse_dataset_and_skips_archived_items(self):
        lf = FakeLangfuse(rows("train", 2))
        lf.items.append(SimpleNamespace(status="ARCHIVED", **rows("test", 1)[0]))
        first, second, third = lf.patches()
        with first, second, third:
            items = cmd.parse_items(cmd.load_rows(None))
        self.assertEqual(lf.listed, ["kbo-user-classifier"])
        self.assertEqual([item["split"] for item in items], ["train", "train"])

    def run_from_langfuse(self, lf, *extra, output="out.json"):
        for patcher in lf.patches():
            patcher.start()
            self.addCleanup(patcher.stop)
        stdout = StringIO()
        call_command("llmops_gepa", "--dataset", "kbo-verify", "--ledger", str(self.dir / f"{output}.used"),
                     "--min-train", "8", "--min-test", "4", "--run", "--max-cost", "1",
                     "--output", str(self.dir / output), *extra, stdout=stdout, stderr=stdout)
        return stdout.getvalue()

    def test_langfuse_items_are_compared_as_two_experiment_runs(self):
        lf = FakeLangfuse(self.data())
        self.run_from_langfuse(lf)
        self.assertEqual(lf.listed, ["kbo-verify"])
        self.assertEqual([name for name, _, _ in lf.runs], ["kbo-kbo-verify"] * 2)
        self.assertEqual([run.rsplit(":", 1)[0] for _, run, _ in lf.runs], ["kbo-verify:gepa-current", "kbo-verify:gepa-new"])
        self.assertEqual(self.report()["langfuse_experiments"], {"current": lf.runs[0][1], "new": lf.runs[1][1]})
        test_ids = sorted(r["id"] for r in self.data() if r["metadata"]["split"] == "test")
        scores = []
        for _, _, results in lf.runs:  # 시험용만, 문항별 3회 완전 일치 비율을 experiment_score 로
            self.assertEqual(sorted(r.item.id for r in results), test_ids)
            self.assertTrue(all(len(r.output["runs"]) == 3 for r in results))
            self.assertEqual({r.evaluations[0].name for r in results}, {"experiment_score"})
            scores.append(sum(r.evaluations[0].value for r in results))
        self.assertEqual(scores, [5, 8])

    def test_langfuse_record_failure_keeps_the_file_result(self):
        text = self.run_from_langfuse(FakeLangfuse(self.data(), fail_experiment=True))
        report = self.report()
        self.assertEqual((report["status"], report["langfuse_experiments"]), ("ok", {"error": "ConnectionError"}))
        self.assertEqual(report["comparison"]["전체"]["new"]["median"]["exact"], 8)
        self.assertIn("Langfuse 실험 기록에 실패", text)

    def test_reflection_failure_is_partial_and_provider_text_is_not_printed(self):
        self.use(self.jev, FakeReflector(fail=lambda n: n == 1))
        with self.assertRaisesMessage(CommandError, "실패"):
            self.call(self.data())
        report = self.report()
        self.assertEqual((report["status"], report["failed_reflections"]), ("partial_failure", 1))
        self.assertEqual(report["errors"], {"ConnectionError": 1})
        self.assertNotIn("sk-provider-echo", self.output_text + json.dumps(report))
