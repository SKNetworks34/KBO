"""LLMOps eval APIs: auth, review lock, auto-queue, dataset, experiment/judge gates."""
import json
import os
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.models import LlmopsDailySpend, LlmopsEvalConfig, LlmopsReviewLock
from llm.service import langfuse_admin, llmops_budget, llmops_eval, llmops_pii, prompts
from llm.v2.middleware import jev_guidelines


def _clear():
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_PUBLIC_URL",
                "LLMOPS_EXPERIMENT_ENABLED", "LLMOPS_JUDGE_ENABLED",
                "LLMOPS_JEV_PICK_LIMIT", "LLMOPS_JEV_PICK_DAILY_BUDGET"):
        os.environ.pop(key, None)


def _enable():
    os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
    os.environ["LANGFUSE_SECRET_KEY"] = "sk-secret-test"
    os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"


def _page(rows):
    return SimpleNamespace(data=rows, meta=SimpleNamespace(total_pages=1, cursor=None))


@override_settings(ROOT_URLCONF="config.urls")
class LlmopsEvalApiTests(TestCase):
    def setUp(self):
        _clear()
        self.addCleanup(_clear)
        User = get_user_model()
        self.staff = User.objects.create_user(username="eval-staff", password="x", is_staff=True)
        self.admin = User.objects.create_user(username="eval-admin", password="x", is_superuser=True)
        self.other = User.objects.create_user(username="eval-admin-2", password="x", is_superuser=True)

    def member(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def test_auth_and_unconfigured(self):
        path = "/api/admin/llmops/evals/queue/"
        for client in (APIClient(), self.member(self.staff)):
            self.assertIn(client.get(path).status_code, (401, 403))
        response = self.member(self.admin).get(path)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("sk-secret-test", json.dumps(response.data))

    def test_final_answer_skips_jev_classifier_output(self):
        jev = {"id": "j", "type": "GENERATION", "name": "jev", "output": {"model": "typesafe/jev-1"}, "children": []}
        root = {"id": "r", "type": "AGENT", "name": "LangGraph", "children": [jev], "output": json.dumps({"messages": [
            {"type": "human", "content": "질문"}, {"type": "ai", "content": [{"type": "text", "text": "오늘 경기는 없습니다."}]}]})}
        self.assertEqual(llmops_eval._answer({"tree": [root]}), "오늘 경기는 없습니다.")
        root["output"] = None  # no root output: last GENERATION output
        gen = {"id": "g", "type": "GENERATION", "name": "chat", "output": {"type": "ai", "content": "마지막 답"}, "children": []}
        self.assertEqual(llmops_eval._answer({"tree": [dict(root, children=[gen, jev])]}), "마지막 답")

    def test_run_turn_charges_usage_even_when_turn_raises(self):
        charged = []
        with patch("llm.v2.agent.chain.get_graph", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                llmops_eval._run_turn("q", "production", charged.append)
        self.assertEqual(charged, [None])

    def test_queue_item_rejects_bad_trace_id(self):
        _enable()
        admin = self.member(self.admin)
        bad = admin.post("/api/admin/llmops/evals/queue-items/", {"trace_id": "bad id"}, format="json")
        self.assertEqual(bad.status_code, 400)
        with patch.object(llmops_eval, "queue_trace", return_value={"queued": True, "added": True, "trace_id": "abc_1", "queue_id": "q1"}) as mocked:
            ok = admin.post("/api/admin/llmops/evals/queue-items/", {"trace_id": "abc_1"}, format="json")
        self.assertEqual(ok.status_code, 201)
        mocked.assert_called()

    def test_review_lock_blocks_other_admin(self):
        _enable()
        LlmopsReviewLock.objects.create(
            item_id="item-1", queue_id="q1", reviewer=llmops_eval.reviewer_hash(self.admin),
            expires_at=timezone.now() + timedelta(seconds=60),
        )
        queue = SimpleNamespace(id="q1", name="feedback-review", score_config_ids=["cfg"])
        item = SimpleNamespace(id="item-1", object_id="t1", status="PENDING")
        client = MagicMock()
        client.api.annotation_queues.get_queue_item.return_value = item
        with patch.object(llmops_eval, "_lf", return_value=client), \
             patch.object(llmops_eval, "_queue", return_value=queue), \
             patch.object(langfuse_admin, "trace_detail", return_value={"question": "q", "tree": [], "latency_ms": 1, "feedback": None}):
            response = self.member(self.other).post("/api/admin/llmops/evals/queue/item-1/")
        self.assertEqual(response.status_code, 409)

    def test_skipping_releases_only_my_own_lock(self):
        _enable()
        for item_id, user in (("item-1", self.admin), ("item-2", self.other)):
            LlmopsReviewLock.objects.create(item_id=item_id, queue_id="q1", reviewer=llmops_eval.reviewer_hash(user),
                                            expires_at=timezone.now() + timedelta(seconds=60))
        admin = self.member(self.admin)
        path = "/api/admin/llmops/evals/queue/{}/"
        for client in (APIClient(), self.member(self.staff)):
            self.assertIn(client.delete(path.format("item-1")).status_code, (401, 403))
        self.assertEqual(LlmopsReviewLock.objects.count(), 2)
        # 내 잠금, 이미 푼 잠금, 남의 잠금, 없는 항목 모두 성공하고 남의 잠금은 남는다.
        for item_id in ("item-1", "item-1", "item-2", "none"):
            self.assertEqual(admin.delete(path.format(item_id)).status_code, 200, item_id)
        self.assertEqual(list(LlmopsReviewLock.objects.values_list("item_id", flat=True)), ["item-2"])
        self.assertEqual(admin.delete(path.format("bad%20id")).status_code, 400)

    def test_submit_writes_annotation_score_and_completes_item(self):
        _enable()
        reviewer = llmops_eval.reviewer_hash(self.admin)
        LlmopsReviewLock.objects.create(item_id="item-1", queue_id="q1", reviewer=reviewer, expires_at=timezone.now() + timedelta(seconds=60))
        queue = SimpleNamespace(id="q1", name="feedback-review", score_config_ids=["cfg-1"])
        item = SimpleNamespace(id="item-1", object_id="t1", status="PENDING")
        client = MagicMock()
        client.api.annotation_queues.get_queue_item.return_value = item
        client.api.annotation_queues.list_queue_items.return_value = _page([])
        client.api.scores.create.return_value = SimpleNamespace(message="Accepted")
        with patch.object(llmops_eval, "_lf", return_value=client), \
             patch.object(llmops_eval, "_queue", return_value=queue):
            response = self.member(self.admin).post(
                "/api/admin/llmops/evals/queue/item-1/review/", {"verdict": "incorrect", "memo": "근거 부족"}, format="json",
            )
        self.assertEqual(response.status_code, 200)
        created = client.api.scores.create.call_args.kwargs["request"][0]
        self.assertEqual(created.source, "ANNOTATION")
        self.assertEqual(created.queue_id, "q1")
        self.assertEqual(created.config_id, "cfg-1")
        self.assertEqual(created.value, "incorrect")
        client.api.annotation_queues.update_queue_item.assert_called()

    def _review(self, user, status, previous_reviewer=None, rejected=0, **body):
        queue = SimpleNamespace(id="q1", name="feedback-review", score_config_ids=["cfg-1"])
        client = MagicMock()
        client.api.annotation_queues.get_queue_item.return_value = SimpleNamespace(id="item-1", object_id="t1", status=status)
        client.api.annotation_queues.list_queue_items.return_value = _page([])
        client.api.scores.create.return_value = SimpleNamespace(rejected=rejected)  # 202 응답에는 rejected 가 없다
        client.api.scores.get_many.return_value = SimpleNamespace(data=[SimpleNamespace(
            value="incorrect", metadata={"reviewer": previous_reviewer})] if previous_reviewer else [])
        with patch.object(llmops_eval, "_lf", return_value=client), patch.object(llmops_eval, "_queue", return_value=queue):
            response = self.member(user).post("/api/admin/llmops/evals/queue/item-1/review/",
                                              {"verdict": "correct", **body}, format="json")
        return response, client

    def test_the_same_admin_changes_a_completed_verdict_without_a_lock(self):
        _enable()
        mine = llmops_eval.reviewer_hash(self.admin)
        with self.assertLogs("llm.service.llmops_eval", "INFO") as logs:
            response, client = self._review(self.admin, "COMPLETED", mine, change=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(response.data), ["next_id", "pending", "progress", "saved"])
        created = client.api.scores.create.call_args.kwargs["request"][0]
        self.assertEqual((created.id, created.value, created.metadata["reviewer"]), ("review-item-1", "correct", mine))
        self.assertEqual(client.api.scores.get_many.call_args.kwargs["id"], "review-item-1")
        client.api.annotation_queues.update_queue_item.assert_not_called()
        self.assertIn("review_change", "\n".join(logs.output))

    def test_only_the_reviewer_of_a_completed_item_can_change_it(self):
        _enable()
        mine = llmops_eval.reviewer_hash(self.admin)
        for user, status, previous in ((self.other, "COMPLETED", mine), (self.admin, "PENDING", mine),
                                       (self.admin, "COMPLETED", None)):
            response, client = self._review(user, status, previous, change=True)
            self.assertEqual(response.status_code, 409, (status, previous))
            client.api.scores.create.assert_not_called()
        response, client = self._review(self.admin, "COMPLETED", mine)  # change 없이는 지금처럼 잠금이 필요하다
        self.assertEqual(response.status_code, 409)

    def test_changing_before_langfuse_shows_the_score_asks_to_try_again(self):
        _enable()
        response, client = self._review(self.admin, "COMPLETED", change=True)  # 저장 직후라 score 가 아직 조회되지 않는다
        self.assertEqual((response.status_code, response.data["detail"]), (409, "아직 저장 중이에요. 잠시 뒤 다시 눌러 주세요."))
        client.api.scores.create.assert_not_called()
        response, _ = self._review(self.other, "COMPLETED", llmops_eval.reviewer_hash(self.admin), change=True)
        self.assertEqual(response.data["detail"], "완료한 판정은 판정한 관리자 본인만 바꿀 수 있어요.")

    def test_a_verdict_langfuse_rejects_does_not_complete_the_item(self):
        _enable()
        LlmopsReviewLock.objects.create(item_id="item-1", queue_id="q1", reviewer=llmops_eval.reviewer_hash(self.admin),
                                        expires_at=timezone.now() + timedelta(seconds=60))
        response, client = self._review(self.admin, "PENDING", rejected=1)
        self.assertEqual(response.status_code, 502)
        client.api.annotation_queues.update_queue_item.assert_not_called()
        self.assertTrue(LlmopsReviewLock.objects.filter(item_id="item-1").exists())  # 그대로 다시 저장할 수 있다

    def test_saving_with_an_expired_lock_is_refused(self):
        _enable()
        LlmopsReviewLock.objects.create(item_id="item-1", queue_id="q1", reviewer=llmops_eval.reviewer_hash(self.admin),
                                        expires_at=timezone.now() - timedelta(seconds=1))
        response, client = self._review(self.admin, "PENDING")
        self.assertEqual(response.status_code, 409)
        client.api.scores.create.assert_not_called()

    def test_an_opened_item_stays_locked_for_ten_minutes(self):
        _enable()
        client = MagicMock()
        client.api.annotation_queues.get_queue_item.return_value = SimpleNamespace(id="item-1", object_id="t1", status="PENDING")
        with patch.object(llmops_eval, "_lf", return_value=client), \
             patch.object(llmops_eval, "_queue", return_value=SimpleNamespace(id="q1", name="feedback-review")), \
             patch.object(langfuse_admin, "trace_detail", return_value={"question": "q", "tree": []}):
            response = self.member(self.admin).post("/api/admin/llmops/evals/queue/item-1/")
        self.assertEqual(response.status_code, 200)
        left = LlmopsReviewLock.objects.get(item_id="item-1").expires_at - timezone.now()
        self.assertAlmostEqual(left.total_seconds(), 600, delta=30)

    def test_rules_roundtrip(self):
        _enable()
        admin = self.member(self.admin)
        saved = admin.post("/api/admin/llmops/evals/rules/", {"rules": {"error": {"enabled": False, "sample_rate": 0.5}}}, format="json")
        self.assertEqual(saved.status_code, 200)
        self.assertFalse(saved.data["rules"]["error"]["enabled"])
        self.assertEqual(saved.data["rules"]["error"]["sample_rate"], 0.5)

    def test_auto_queue_dry_run_is_idempotent_and_samples(self):
        _enable()
        traces_obs = [
            {"id": "a", "traceId": "t-down", "type": "CHAIN", "name": "LangGraph", "startTime": "2026-12-20T15:00:00.000Z",
             "endTime": "2026-12-20T15:00:01.000Z", "parentObservationId": None, "level": "DEFAULT", "metadata": {},
             "input": "q", "projectId": "kbo-chat"},
        ]
        scores = [{"name": "user_feedback", "value": 0, "subject": {"id": "t-down"}}]
        lf = MagicMock()
        queue = SimpleNamespace(id="q1", name="feedback-review")
        with patch.object(langfuse_admin, "observations", return_value=(traces_obs, False)), \
             patch.object(langfuse_admin, "scores", return_value=(scores, False)), \
             patch.object(llmops_eval, "_lf", return_value=lf), \
             patch.object(llmops_eval, "_queue", return_value=queue), \
             patch.object(llmops_eval, "queued_trace_ids", return_value=set()):
            dry = llmops_eval.auto_queue(dry_run=True)
            self.assertGreaterEqual(dry["unique"], 1)
            lf.api.annotation_queues.create_queue_item.assert_not_called()
            first = llmops_eval.auto_queue(dry_run=False)
            self.assertEqual(first["added"], 1)
            with patch.object(llmops_eval, "queued_trace_ids", return_value={"t-down"}):
                second = llmops_eval.auto_queue(dry_run=False)
            self.assertEqual(second["added"], 0)

    def test_experiment_and_judge_default_off(self):
        _enable()
        admin = self.member(self.admin)
        exp = admin.post("/api/admin/llmops/evals/experiments/", {"dataset": "kbo-feedback-reviewed", "prompt_label": "production"}, format="json")
        self.assertEqual(exp.status_code, 409)
        judge = admin.post("/api/admin/llmops/evals/judge/", {}, format="json")
        self.assertEqual(judge.status_code, 409)

    def test_compare_sorts_regressions_first(self):
        LlmopsEvalConfig.objects.create(key="experiment:base", value={
            "score": 1, "cost": 0.1, "latency_ms": 10,
            "items": [{"item_id": "a", "score": 1, "cost": 0.1, "latency_ms": 10}, {"item_id": "b", "score": 1, "cost": 0.1, "latency_ms": 10}],
        })
        LlmopsEvalConfig.objects.create(key="experiment:cand", value={
            "score": 0.5, "cost": 0.2, "latency_ms": 20,
            "items": [{"item_id": "a", "score": 0, "cost": 0.2, "latency_ms": 30}, {"item_id": "b", "score": 1, "cost": 0.1, "latency_ms": 10}],
        })
        data = llmops_eval.compare_experiments("base", "cand")
        self.assertEqual(data["results"][0]["item_id"], "a")
        self.assertLess(data["results"][0]["score_delta"], 0)

    def test_experiment_command_exits_when_score_drops(self):
        _enable()
        LlmopsEvalConfig.objects.create(key="experiment:base", value={"score": 1.0, "items": []})
        with patch.dict(os.environ, {"LLMOPS_EXPERIMENT_ENABLED": "true", "LLMOPS_EXPERIMENT_DAILY_BUDGET": "10"}), \
             patch.object(llmops_eval, "run_experiment_job", return_value={"score": 0.2, "run_name": "cand"}):
            with self.assertRaises(SystemExit) as raised:
                call_command("llmops_experiment", "--dataset", "kbo-feedback-reviewed", "--baseline", "base")
        self.assertEqual(raised.exception.code, 1)

    def test_experiment_command_without_score_is_unscored_exit_2(self):
        _enable()
        LlmopsEvalConfig.objects.create(key="experiment:base", value={"score": 1.0, "items": []})
        with patch.object(llmops_eval, "run_experiment_job", return_value={"score": None, "run_name": "cand"}):
            with self.assertRaises(SystemExit) as raised:
                call_command("llmops_experiment", "--dataset", "d", "--baseline", "base")
        self.assertEqual(raised.exception.code, 2)

    def test_missing_baseline_fails_before_any_spend(self):
        _enable()
        lf = MagicMock()
        lf.api.experiments.list_items.return_value = SimpleNamespace(data=[], meta=SimpleNamespace(cursor=None))
        env = {"LLMOPS_EXPERIMENT_ENABLED": "true", "LLMOPS_EXPERIMENT_DAILY_BUDGET": "10"}
        with patch.dict(os.environ, env), patch.object(llmops_eval, "_lf", return_value=lf):
            with self.assertRaises(llmops_eval.LlmopsEvalError) as raised:
                llmops_eval.run_experiment_job("d", "production", baseline="nope")
        self.assertEqual(raised.exception.status, 404)
        lf.get_dataset.assert_not_called()
        self.assertFalse(LlmopsDailySpend.objects.exists())

    def test_baseline_read_from_langfuse_experiments_api(self):
        item = SimpleNamespace(
            experiment_item_id="i1", output={"cost": None, "latency_ms": 5},
            scores=[SimpleNamespace(name="experiment_score", value=1.0)],
        )
        lf = MagicMock()
        lf.api.experiments.list_items.return_value = SimpleNamespace(data=[item], meta=SimpleNamespace(cursor=None))
        with patch.object(llmops_eval, "_lf", return_value=lf):
            base = llmops_eval._run_summary("remote-run")
        self.assertEqual(lf.api.experiments.list_items.call_args.kwargs["experiment_name"], "remote-run")
        self.assertEqual((base["score"], base["cost"], base["latency_ms"]), (1.0, None, 5))

    def test_usage_cost_none_when_unpriced(self):
        self.assertIsNone(llmops_eval._usage_cost({"unknown-model": {"input_tokens": 5, "output_tokens": 5}}))
        self.assertIsNone(llmops_eval._usage_cost({}))
        self.assertGreater(llmops_eval._usage_cost({"gpt-6-luna": {"input_tokens": 1000, "output_tokens": 1000}}), 0)

    @patch.object(llmops_eval, "JUDGE_COST", 0.5)
    def test_judge_reserves_and_settles_actual_cost(self):
        env = {"LLMOPS_JUDGE_DAILY_BUDGET": "1"}
        with patch.dict(os.environ, env), patch.object(llmops_eval, "_call_judge", return_value={"verdict": "correct", "comment": "", "cost": 0.1}):
            llmops_eval._judge_reserved("q", "a")
        row = LlmopsDailySpend.objects.get(scope="judge")
        self.assertEqual((float(row.reserved_usd), float(row.spent_usd)), (0.0, 0.1))
        with patch.dict(os.environ, env), patch.object(llmops_eval, "_call_judge", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                llmops_eval._judge_reserved("q", "a")
        row.refresh_from_db()
        self.assertEqual((float(row.reserved_usd), float(row.spent_usd)), (0.0, 0.1))
        with patch.dict(os.environ, {"LLMOPS_JUDGE_DAILY_BUDGET": "0.1"}):
            with self.assertRaises(llmops_eval.LlmopsEvalError) as raised:
                llmops_eval._judge_reserved("q", "a")
        self.assertEqual(raised.exception.status, 429)

    def test_the_judge_prompt_adds_history_and_required_content_only_when_given(self):
        sent = []
        model = MagicMock()
        model.invoke.side_effect = lambda prompt: sent.append(prompt) or SimpleNamespace(content="verdict=correct")
        with patch("llm.v2.agent.common.llm", return_value=model):
            llmops_eval._call_judge("q", "a")
            llmops_eval._call_judge("그럼 내일은?", "없어요",
                                    [{"role": "human", "content": "오늘 경기 있어?"}, {"role": "ai", "content": "네"}], ["구장 이름"])
        self.assertEqual(sent[0], "다음 챗봇 질문과 답을 correct/incorrect/unsafe 중 하나로만 판정하세요.\n"
                                  "질문: q\n답: a\n형식: verdict=<값>")
        self.assertIn("앞 대화:\n사용자: 오늘 경기 있어?\n챗봇: 네\n", sent[1])
        self.assertIn("- 구장 이름\n질문: 그럼 내일은?\n답: 없어요\n", sent[1])

    def test_experiment_scoring_gets_history_and_required_content(self):
        _enable()
        history = [{"role": "human", "content": "오늘 경기"}]
        item = SimpleNamespace(id="i1", input={"question": "그럼 내일은?", "history": history},
                               expected_output={"required_content": ["구장 이름"]})
        ds = MagicMock()
        ds.items = [item]
        ds.run_experiment.side_effect = lambda **kwargs: SimpleNamespace(
            item_results=[SimpleNamespace(item=item, output=kwargs["task"](item=item))])
        lf = MagicMock()
        lf.get_dataset.return_value = ds
        env = {"LLMOPS_EXPERIMENT_ENABLED": "true", "LLMOPS_EXPERIMENT_DAILY_BUDGET": "10",
               "LLMOPS_JUDGE_ENABLED": "true", "LLMOPS_JUDGE_DAILY_BUDGET": "1"}
        with patch.dict(os.environ, env), patch.object(llmops_eval, "_lf", return_value=lf), \
             patch.object(llmops_eval, "_run_turn", return_value={"output": "없어요", "latency_ms": 1, "cost": 0.0}), \
             patch.object(llmops_eval, "_call_judge", return_value={"verdict": "correct", "comment": "", "cost": 0.0}) as judge:
            summary = llmops_eval.run_experiment_job("kbo-user-answer", "")
        self.assertEqual(judge.call_args.args, ("그럼 내일은?", "없어요", history, ["구장 이름"]))
        self.assertEqual(summary["score"], 1.0)

    def test_online_scoring_gets_the_conversation_history(self):
        _enable()
        rows = [{"id": "g", "traceId": "t1", "type": "CHAIN", "name": "LangGraph", "startTime": "2026-12-20T00:00:00.000Z"}]
        lf = MagicMock()
        lf.api.scores.get_many.return_value = SimpleNamespace(data=[])
        history = [{"role": "human", "content": "오늘 경기"}]
        env = {"LLMOPS_JUDGE_ENABLED": "true", "LLMOPS_JUDGE_SAMPLE_RATE": "1", "LLMOPS_JUDGE_DAILY_BUDGET": "1"}
        with patch.dict(os.environ, env), patch.object(llmops_eval, "_lf", return_value=lf), \
             patch.object(langfuse_admin, "observations", return_value=(rows, False)), \
             patch.object(langfuse_admin, "scores", return_value=([], False)), \
             patch.object(langfuse_admin, "trace_detail", return_value={"question": "그럼 내일은?", "tree": []}), \
             patch.object(langfuse_admin, "conversation", return_value={"history": history}), \
             patch.object(llmops_eval, "_call_judge", return_value={"verdict": "correct", "comment": "", "cost": 0.0}) as judge:
            llmops_eval.run_judge()
        self.assertEqual(judge.call_args.args, ("그럼 내일은?", "", history, ()))

    def test_prompt_label_is_passed_to_lookup(self):
        client = MagicMock()
        client.get_prompt.return_value = MagicMock(compile=MagicMock(return_value="x"), is_fallback=False)
        token = prompts.prompt_label.set("candidate")
        try:
            with patch.object(prompts.langfuse_tracing, "configured", return_value=True), \
                 patch.object(prompts.langfuse_tracing, "client", return_value=client):
                prompts.get_prompt("kbo/label-test", "fallback")
        finally:
            prompts.prompt_label.reset(token)
        self.assertEqual(client.get_prompt.call_args.kwargs["label"], "candidate")

    def test_bad_item_id_is_400(self):
        _enable()
        response = self.member(self.admin).post("/api/admin/llmops/evals/queue/bad%20id/")
        self.assertEqual(response.status_code, 400)

    def test_dry_run_rules_do_not_create_config_row(self):
        llmops_eval.rules()
        self.assertFalse(LlmopsEvalConfig.objects.filter(key="auto_queue").exists())

    def test_judge_status_agreement(self):
        _enable()
        scores = [
            {"name": "review_verdict", "value": "correct", "subject": {"id": "t1"}},
            {"name": "judge_verdict", "value": "correct", "subject": {"id": "t1"}},
            {"name": "judge_score", "value": 1.0, "subject": {"id": "t1"}},
            {"name": "judge_score", "value": 0.0, "subject": {"id": "t2"}},
            {"name": "review_verdict", "value": "incorrect", "subject": {"id": "t2"}},
            {"name": "judge_verdict", "value": "correct", "subject": {"id": "t2"}},
        ]
        with patch.object(langfuse_admin, "scores", return_value=(scores, False)):
            data = llmops_eval.judge_status()
        self.assertEqual(data["paired"], 2)
        self.assertEqual(data["agree"], 1)
        self.assertEqual(data["agreement"], 0.5)


PHONE = "010-1234-5678"
_REAL_LABEL_MANY = llmops_pii.label_many
_REAL_JEV_CLIENT = jev_guidelines._client.__wrapped__  # 캐시 없이 실제 생성자


def _fake_masking(texts, names=None):
    return [{"masked": text.replace(PHONE, "[전화번호]"), "spans": [], "status": "none", "model": True} for text in texts]


class _FakeJev:
    """answers(state) -> {기준 이름: 확률}. None 은 깨진 응답, 예외는 호출 실패."""

    def __init__(self):
        self.answers, self.on_call, self.states = lambda state: {}, None, []

    def invoke(self, payload):
        self.states.append(payload["state"])
        if self.on_call:
            self.on_call()
        values = self.answers(payload["state"])
        nouls = {} if values is None else {name: SimpleNamespace(noul=values.get(name, 0.0)) for name in payload["questions"]}
        return SimpleNamespace(nouls=nouls, usage=SimpleNamespace(input_tokens=1000, output_tokens=0))


@override_settings(ROOT_URLCONF="config.urls")
class LlmopsJevPickTests(TestCase):
    def setUp(self):
        _clear()
        self.addCleanup(_clear)
        _enable()
        self.admin = get_user_model().objects.create_user(username="pick-admin", password="x", is_superuser=True)
        self.obs, self.talks, self.scores, self.queued = [], {}, [], set()
        self.jev, self.lf, self.saved = _FakeJev(), MagicMock(), {}
        self.lf.api.annotation_queues.create_queue_item.side_effect = (
            lambda queue_id, object_id, object_type: self.queued.add(object_id))
        self.lf.api.scores.create.side_effect = lambda request: (
            self.saved.update({score.id: score for score in request}) or SimpleNamespace(rejected=0))
        for target, name, fake in (
            (langfuse_admin, "observations", lambda *args, **kwargs: (list(self.obs), False)),
            (langfuse_admin, "scores", lambda start, end, name=None: (
                [row for row in self.scores if name in (None, row["name"])], False)),
            (langfuse_admin, "conversation", lambda trace_id: self.talks[trace_id]),
            (llmops_eval, "_lf", lambda: self.lf),
            (llmops_eval, "_queue", lambda lf, name: SimpleNamespace(id="q1", name=name)),
            (llmops_eval, "queued_trace_ids", lambda lf, queue_id: set(self.queued)),
            (llmops_pii, "model_ready", lambda: True),
            (llmops_pii, "public_names", lambda: set()),
            (llmops_pii, "label_many", _fake_masking),
            (jev_guidelines, "_client", lambda: self.jev),
        ):
            patcher = patch.object(target, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def add(self, trace_id, question="순위 알려줘", answer="답이에요.", capabilities=(), feedback=None, root=True):
        minute = len(self.talks)
        self.obs.append({
            "id": f"r-{trace_id}", "traceId": trace_id, "type": "CHAIN", "name": "LangGraph",
            "parentObservationId": None if root else "turn", "startTime": f"2026-12-28T10:{minute:02d}:00.000Z",
            "endTime": f"2026-12-28T10:{minute:02d}:01.000Z", "level": "DEFAULT", "metadata": {},
        })
        self.talks[trace_id] = {
            "question": question, "history": [], "answer": answer, "jev_allowed": True,
            "capabilities": list(capabilities), "course_request": "NONE",
        }
        if feedback:
            self.scores.append({"name": "user_feedback", "value": 0, "subject": {"id": trace_id}})

    def turn_on(self, **rule):
        llmops_eval.save_rules({"jev_pick": {"enabled": True, "sample_rate": 0, **rule}}, self.admin)

    def pick(self):
        return llmops_eval.auto_queue()["jev_pick"]

    def records(self):
        return {row.value["trace_id"]: row.value for row in LlmopsEvalConfig.objects.filter(key__startswith="jev_pick:")}

    def score(self, trace_id):
        score = self.saved[f"jev-pick-{trace_id}"]
        self.assertEqual((score.trace_id, score.name, score.data_type), (trace_id, "jev_pick", "CATEGORICAL"))
        return score.value, score.comment

    def untouched(self):
        self.assertEqual((self.jev.states, self.records(), self.saved, self.queued), ([], {}, {}, set()))

    def test_the_rule_is_off_by_default_and_for_a_config_saved_without_it(self):
        self.assertFalse(llmops_eval.rules()["jev_pick"]["enabled"])
        LlmopsEvalConfig.objects.create(key="auto_queue", value={
            name: {"enabled": True, "sample_rate": 1.0} for name in llmops_eval.RULES})
        self.assertFalse(llmops_eval.rules()["jev_pick"]["enabled"])
        self.add("t1")
        self.assertNotIn("jev_pick", llmops_eval.auto_queue())
        self.untouched()

    def test_dry_run_never_calls_the_model(self):
        self.turn_on()
        self.add("t1")
        self.assertNotIn("jev_pick", llmops_eval.auto_queue(dry_run=True))
        self.untouched()

    def test_a_picked_conversation_is_queued_with_masked_input_and_only_fixed_reason_names(self):
        self.turn_on()
        self.add("t1", question=f"잠실 주차 요금과 셔틀 알려줘 {PHONE}", answer="주차 요금은 3천원이에요.",
                 capabilities=["parking_transport"])
        self.jev.answers = lambda state: {"missing_info": 0.5, "unanswered": 0.49}
        self.assertEqual(self.pick()["picked"], 1)
        self.assertEqual(self.queued, {"t1"})
        state = self.jev.states[0]
        self.assertNotIn(PHONE, state)
        for part in ("[전화번호]", "주차 요금은 3천원이에요.", "parking_transport"):
            self.assertIn(part, state)
        self.assertEqual(self.records(), {"t1": {"trace_id": "t1"}})  # 물어본 표시에는 글이 없다
        self.assertEqual(self.score("t1"), ("picked", "missing_info"))

    def test_the_four_existing_rules_give_the_same_result_with_the_pick_rule_on(self):
        self.add("down", feedback="down")
        self.add("plain")
        before = llmops_eval.auto_queue()
        self.queued.clear()
        self.turn_on()
        after = llmops_eval.auto_queue()
        for key in ("candidates", "unique", "added", "p95_ms", "truncated"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["candidates"], {"thumbs_down": 1, "jev_reject": 0, "error": 0, "slow": 0})
        self.assertEqual(self.queued, {"down"})

    def test_rule_hits_queued_items_unfinished_turns_and_empty_questions_are_not_asked(self):
        self.turn_on()
        llmops_eval.save_rules({"thumbs_down": {"sample_rate": 0}}, self.admin)  # 샘플에서 빠져도 규칙에 걸린 대화다
        self.add("down", question="down 질문", feedback="down")
        self.add("queued", question="queued 질문")
        self.add("running", question="running 질문", root=False)
        self.add("silent", question="")
        self.add("fresh", question="fresh 질문")
        self.queued.add("queued")
        self.assertEqual(self.pick()["asked"], 1)
        self.assertIn("fresh 질문", self.jev.states[0])
        self.assertEqual(sorted(self.records()), ["fresh", "silent"])  # 질문이 없는 대화는 표시만 남는다

    def test_a_finished_conversation_without_a_question_is_marked_and_not_fetched_again(self):
        self.turn_on(sample_rate=1)
        self.add("silent", question="")
        for _ in range(2):
            out = self.pick()
            self.assertEqual((out["asked"], out["picked"], out["checked"], out["errors"]), (0, 0, 0, 0))
        langfuse_admin.conversation.assert_called_once_with("silent")
        self.assertEqual((self.jev.states, self.saved, self.queued), ([], {}, set()))
        self.assertEqual(self.records(), {"silent": {"trace_id": "silent"}})

    def test_nothing_is_sent_when_the_pii_model_is_not_ready_or_there_is_no_key(self):
        self.turn_on()
        self.add("t1")
        llmops_pii.model_ready.side_effect = lambda: False
        self.assertEqual(self.pick()["stopped"], "pii")
        llmops_pii.model_ready.side_effect = lambda: True
        jev_guidelines._client.side_effect = KeyError("OPENROUTER_API_KEY")
        self.assertEqual(self.pick()["stopped"], "no_key")
        self.untouched()

    def test_a_conversation_the_pii_model_did_not_label_is_neither_sent_nor_marked(self):
        self.turn_on()
        self.add("t1", question="첫 질문")
        self.add("t2", question="둘째 질문")
        llmops_pii.label_many.side_effect = lambda texts, names=None: [
            {**row, "model": not texts[0].startswith("첫")} for row in _fake_masking(texts)]
        out = self.pick()
        self.assertEqual((out["asked"], out["pii_skipped"]), (1, 1))
        self.assertEqual(list(self.records()), ["t2"])
        llmops_pii.label_many.side_effect = _fake_masking
        self.assertEqual(self.pick()["asked"], 1)
        self.assertEqual(sorted(self.records()), ["t1", "t2"])

    def test_a_question_or_answer_that_still_needs_a_human_check_is_never_sent(self):
        self.turn_on(sample_rate=1)
        for index, cue in enumerate(("당뇨", "고혈압", "임신")):
            self.add(f"q{index}", question=f"저는 {cue}인데 잠실에서 뭐 먹을까?")
        self.add("a", answer="알레르기가 있으면 성분표를 확인하세요.")
        self.add("ok", question="순위 알려줘")
        llmops_pii.label_many.side_effect = _REAL_LABEL_MANY  # "확인 필요"는 실제 판정 규칙을 쓴다
        with patch.object(llmops_pii, "_model_spans", side_effect=lambda texts: [[] for _ in texts]):
            out = self.pick()
            again = self.pick()
        self.assertEqual((out["asked"], out["pii_skipped"], out["errors"], out["stopped"]), (1, 4, 0, None))
        self.assertEqual(len(self.jev.states), 1)
        self.assertIn("순위 알려줘", self.jev.states[0])
        self.assertEqual((list(self.saved), self.queued), (["jev-pick-ok"], {"ok"}))
        self.assertEqual(sorted(self.records()), ["a", "ok", "q0", "q1", "q2"])
        self.assertEqual((again["asked"], again["pii_skipped"]), (0, 0))

    def test_a_blank_api_key_stops_the_pick_and_keeps_the_rule_results(self):
        self.turn_on()
        self.add("down", feedback="down")
        self.add("plain")
        jev_guidelines._client.side_effect = _REAL_JEV_CLIENT
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            out = llmops_eval.auto_queue()
        self.assertEqual((out["jev_pick"]["stopped"], out["added"], self.queued), ("no_key", 1, {"down"}))
        self.assertEqual((self.jev.states, self.records(), self.saved), ([], {}, {}))

    def test_each_conversation_is_asked_once_across_repeated_and_overlapping_runs(self):
        self.turn_on()
        self.add("t1")
        self.add("t2")

        def overlap():
            self.jev.on_call = None
            llmops_eval.auto_queue()  # 첫 호출이 끝나기 전에 겹쳐 돈 실행

        self.jev.on_call = overlap
        llmops_eval.auto_queue()
        llmops_eval.auto_queue()
        self.assertEqual(len(self.jev.states), 2)

    def test_a_claim_taken_after_the_list_was_read_is_not_asked(self):
        self.turn_on()
        self.add("t1", question="첫 질문")
        self.add("t2", question="둘째 질문")
        claim = llmops_eval._claim

        def lose_t1(trace_id):
            if trace_id == "t1":
                claim(trace_id)  # 다른 실행이 방금 먼저 잡았다
            return claim(trace_id)

        with patch.object(llmops_eval, "_claim", side_effect=lose_t1):
            self.assertEqual(self.pick()["asked"], 1)
        self.assertIn("둘째 질문", self.jev.states[0])

    def test_a_claim_left_by_a_dead_run_is_retried_and_a_live_one_is_not(self):
        self.turn_on()
        self.add("dead", question="dead 질문")
        self.add("live", question="live 질문")
        for trace_id in ("dead", "live"):
            llmops_eval._claim(trace_id)
        LlmopsEvalConfig.objects.filter(key=llmops_eval._pick_key("dead")).update(
            updated_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.pick()["asked"], 1)
        self.assertIn("dead 질문", self.jev.states[0])

    def test_a_failed_broken_or_unsaved_answer_is_neither_queued_nor_marked(self):
        self.turn_on(sample_rate=1)
        self.add("t1")
        for broken in (MagicMock(side_effect=TimeoutError("synthetic")), lambda state: None,
                       lambda state: {"missing_info": float("nan")}):
            self.jev.answers = broken
            self.assertEqual(self.pick()["errors"], 1)
            self.assertEqual((self.records(), self.saved, self.queued), ({}, {}, set()))
        self.jev.answers = lambda state: {}
        self.lf.api.scores.create.side_effect = lambda request: SimpleNamespace(rejected=1)
        self.assertEqual(self.pick()["errors"], 1)
        self.assertEqual((self.records(), self.queued), ({}, set()))
        self.lf.api.scores.create.side_effect = None
        self.lf.api.scores.create.return_value = SimpleNamespace(rejected=0)
        self.assertEqual(self.pick()["asked"], 1)

    def test_three_failures_in_a_row_stop_the_run_and_each_is_charged_the_reserve(self):
        self.turn_on()
        for i in range(5):
            self.add(f"t{i}")
        self.jev.answers = MagicMock(side_effect=TimeoutError("synthetic"))
        out = self.pick()
        self.assertEqual((len(self.jev.states), out["errors"], out["stopped"]), (3, 3, "errors"))
        self.assertAlmostEqual(llmops_budget.spent("jev_pick"), 3 * llmops_eval.JEV_PICK_COST)

    def test_the_run_limit_stops_the_run_and_is_reported(self):
        self.turn_on()
        for i in range(3):
            self.add(f"t{i}")
        os.environ["LLMOPS_JEV_PICK_LIMIT"] = "2"
        out = self.pick()
        self.assertEqual((out["asked"], out["stopped"]), (2, "limit"))
        out = self.pick()
        self.assertEqual((out["asked"], out["stopped"]), (1, None))

    def test_a_limit_or_budget_that_is_not_finite_is_an_error_and_never_lifts_the_cap(self):
        self.turn_on()
        self.add("t1")
        for name in ("LLMOPS_JEV_PICK_LIMIT", "LLMOPS_JEV_PICK_DAILY_BUDGET"):
            for value in ("nan", "inf"):
                with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                    with self.assertRaises(langfuse_admin.LangfuseAdminError):
                        self.pick()
                    self.assertEqual(self.jev.states, [])

    def test_the_daily_budget_stops_before_the_next_call(self):
        self.turn_on()
        self.add("t1")
        self.add("t2")
        os.environ["LLMOPS_JEV_PICK_DAILY_BUDGET"] = "0.002"  # 예약 한 번 분량
        out = self.pick()
        self.assertEqual((out["asked"], out["stopped"]), (1, "budget"))
        self.assertEqual((len(self.jev.states), len(self.records())), (1, 1))
        self.assertAlmostEqual(llmops_budget.spent("jev_pick"), 1000 * 0.042 / 1_000_000)
        self.assertEqual(self.pick()["asked"], 0)

    def test_a_random_share_of_unpicked_conversations_is_queued_as_a_blind_spot_check(self):
        self.turn_on(sample_rate=1)
        self.add("t1")
        out = self.pick()
        self.assertEqual((out["picked"], out["checked"]), (0, 1))
        self.assertEqual(self.queued, {"t1"})
        self.assertEqual(self.score("t1"), ("check", None))

    def test_the_review_screen_gets_the_reason_and_how_many_checks_found_a_miss(self):
        marks = {"p": ("picked", "unanswered,missing_info"), "c1": ("check", None), "c2": ("check", None),
                 "c3": ("check", None), "n": ("none", None)}
        self.lf.api.annotation_queues.get_queue_item.side_effect = (
            lambda queue_id, item_id: SimpleNamespace(id=item_id, object_id=item_id, status="PENDING"))
        detail = lambda trace_id: {"question": "q", "tree": [], "scores": [
            {"name": "jev_pick", "value": marks[trace_id][0], "comment": marks[trace_id][1]}] if trace_id in marks else []}
        with patch.object(langfuse_admin, "trace_detail", side_effect=detail):
            opened = {key: llmops_eval.open_item(key, self.admin)["jev"] for key in ("p", "c1", "n", "other")}
        self.assertEqual(opened, {"p": {"reasons": ["unanswered", "missing_info"], "check": False},
                                  "c1": {"reasons": [], "check": True}, "n": None, "other": None})
        self.assertIsNone(llmops_eval.jev_check())  # 물어본 적이 없으면 Langfuse 를 읽지 않는다
        llmops_eval._claim("c1")
        self.scores = [{"name": "jev_pick", "value": value, "subject": {"id": trace_id}}
                       for trace_id, (value, _) in marks.items()]
        self.scores += [{"name": "review_verdict", "value": value, "subject": {"id": trace_id}}
                        for trace_id, value in (("c1", "correct"), ("c2", "unsafe"), ("p", "incorrect"), ("n", "incorrect"))]
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.admin)}")
        with patch.object(llmops_eval, "list_queue", return_value={"results": []}):
            response = client.get("/api/admin/llmops/evals/queue/")
        self.assertEqual(response.data["jev_check"], {"reviewed": 2, "missed": 1, "truncated": False})

    def test_the_command_reports_the_pick_counts(self):
        self.turn_on()
        self.add("t1")
        self.jev.answers = lambda state: {"unanswered": 0.9}
        out = StringIO()
        call_command("llmops_auto_queue", stdout=out)
        self.assertIn("jev_pick asked 1 picked 1 checked 0 pii_skipped 0 errors 0 stopped None", out.getvalue())
