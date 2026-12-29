"""LLMOps eval APIs: auth, review lock, auto-queue, dataset, experiment/judge gates."""
import json
import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.models import LlmopsDailySpend, LlmopsEvalConfig, LlmopsReviewLock
from llm.service import langfuse_admin, llmops_eval, prompts


def _clear():
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_PUBLIC_URL",
                "LLMOPS_EXPERIMENT_ENABLED", "LLMOPS_JUDGE_ENABLED"):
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
