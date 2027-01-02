"""Langfuse MVP: 키 없을 때 no-op, 키 있을 때 trace/score/export (모델 호출 없음)."""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import uuid
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from django.conf import settings

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from langchain_core.messages import AIMessage, HumanMessage
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.models import AnswerFeedback, ChatSession
from llm.service import langfuse_tracing
from llm.service.chat_thread import ChatThread


def _clear_langfuse_env():
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        os.environ.pop(key, None)


@override_settings(ROOT_URLCONF="config.urls")
class LangfuseTracingTests(TestCase):
    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)

    def test_disabled_without_keys_returns_empty_config(self):
        handler, config = langfuse_tracing.callback_config()
        self.assertIsNone(handler)
        self.assertEqual(config, {})

    def test_enabled_attaches_callback_handler(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        fake = MagicMock(name="CallbackHandler")
        with patch("langfuse.langchain.CallbackHandler", return_value=fake):
            handler, config = langfuse_tracing.callback_config()
        self.assertIs(handler, fake)
        self.assertEqual(config.get("callbacks"), [fake])

    def _empty_stream(self):
        def gen():
            return
            yield  # pragma: no cover — generator with close()

        return gen()

    def test_frames_without_keys_omit_callbacks_and_trace_id(self):
        from llm.service import chat_v2

        run = {"answer": "", "messages": []}
        stream = MagicMock(side_effect=lambda *a, **k: self._empty_stream())
        with patch("llm.v2.agent.chain.get_graph", return_value=MagicMock(stream=stream)):
            list(chat_v2._frames({"messages": []}, run))
        kwargs = stream.call_args.kwargs
        config = kwargs.get("config") or {}
        self.assertNotIn("callbacks", config)
        self.assertIsNone(run.get("trace_id"))

    def test_frames_with_keys_attach_callback_and_store_trace_id(self):
        from llm.service import chat_v2

        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        fake = MagicMock()
        fake.last_trace_id = "trace-abc"
        run = {"answer": "", "messages": []}
        stream = MagicMock(side_effect=lambda *a, **k: self._empty_stream())
        with patch("langfuse.langchain.CallbackHandler", return_value=fake), \
             patch("llm.v2.agent.chain.get_graph", return_value=MagicMock(stream=stream)), \
             patch.object(langfuse_tracing, "record_jev", MagicMock()):
            list(chat_v2._frames({"messages": []}, run))
        config = stream.call_args.kwargs.get("config") or {}
        self.assertEqual(config.get("callbacks"), [fake])
        self.assertEqual(run.get("trace_id"), "trace-abc")

    def test_final_answer_metadata_includes_trace_id_only_when_present(self):
        from llm.service import chat_runs

        self.assertNotIn("trace_id", chat_runs.answer_metadata("v2", {"answer": "x"}))
        meta = chat_runs.answer_metadata("v2", {"answer": "x", "trace_id": "t-1"})
        self.assertEqual(meta["chain_version"], "v2")
        self.assertEqual(meta["trace_id"], "t-1")

    def _enable_keys(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"

    def _expected_user_id(self, kind, raw):
        digest = hmac.new(
            settings.SECRET_KEY.encode("utf-8"), str(raw).encode("utf-8"), hashlib.sha256,
        ).hexdigest()[:16]
        return f"{kind}:{digest}"

    def test_callback_config_includes_session_hashed_user_and_tags(self):
        self._enable_keys()
        owner = get_user_model().objects.create_user(
            username="llmops-member", password="test-only-password", email="member@example.com",
        )
        session = ChatSession.objects.create(user=owner)
        fake = MagicMock(name="CallbackHandler")
        with patch("langfuse.langchain.CallbackHandler", return_value=fake):
            handler, config = langfuse_tracing.callback_config(session)
        self.assertIs(handler, fake)
        meta = config.get("metadata") or {}
        self.assertEqual(meta.get("langfuse_session_id"), str(session.id))
        self.assertEqual(meta.get("langfuse_user_id"), self._expected_user_id("member", owner.id))
        self.assertIn("chain:v2", meta.get("langfuse_tags") or [])
        dumped = json.dumps(config, default=str)
        self.assertNotEqual(meta.get("langfuse_user_id"), str(owner.id))
        self.assertNotIn(owner.email, dumped)
        self.assertNotIn(owner.username, dumped)
        self.assertNotIn(f"member:{owner.id}", dumped)

        guest = uuid.uuid4()
        guest_session = ChatSession.objects.create(guest=guest)
        with patch("langfuse.langchain.CallbackHandler", return_value=fake):
            _, guest_config = langfuse_tracing.callback_config(guest_session)
        guest_meta = guest_config.get("metadata") or {}
        self.assertEqual(guest_meta.get("langfuse_session_id"), str(guest_session.id))
        self.assertEqual(guest_meta.get("langfuse_user_id"), self._expected_user_id("guest", guest))
        guest_dumped = json.dumps(guest_config, default=str)
        self.assertNotIn(str(guest), guest_dumped)

    def test_callback_config_omits_session_fields_without_keys(self):
        owner = get_user_model().objects.create_user(username="llmops-nokeys", password="test-only-password")
        session = ChatSession.objects.create(user=owner)
        handler, config = langfuse_tracing.callback_config(session)
        self.assertIsNone(handler)
        self.assertEqual(config, {})

    def test_frames_with_keys_put_session_user_tags_on_callback_config(self):
        from llm.service import chat_v2

        self._enable_keys()
        owner = get_user_model().objects.create_user(username="llmops-frames", password="test-only-password")
        session = ChatSession.objects.create(user=owner)
        fake = MagicMock()
        fake.last_trace_id = "trace-abc"
        run = {"answer": "", "messages": []}
        stream = MagicMock(side_effect=lambda *a, **k: self._empty_stream())
        with patch("langfuse.langchain.CallbackHandler", return_value=fake), \
             patch("llm.v2.agent.chain.get_graph", return_value=MagicMock(stream=stream)), \
             patch.object(langfuse_tracing, "record_jev", MagicMock()):
            list(chat_v2._frames({"messages": []}, run, session))
        config = stream.call_args.kwargs.get("config") or {}
        meta = config.get("metadata") or {}
        self.assertEqual(meta.get("langfuse_session_id"), str(session.id))
        self.assertEqual(meta.get("langfuse_user_id"), self._expected_user_id("member", owner.id))
        self.assertIn("chain:v2", meta.get("langfuse_tags") or [])
        dumped = json.dumps(config, default=str)
        self.assertNotEqual(meta.get("langfuse_user_id"), str(owner.id))
        self.assertNotIn(f"member:{owner.id}", dumped)

    def test_failed_and_cancelled_turn_still_records_jev_event(self):
        from llm.service import chat_v2

        self._enable_keys()
        fake = MagicMock()
        fake.last_trace_id = "trace-fail"
        decision = {"allowed": True, "capabilities": ["standings"], "course_request": "NONE"}
        run = {"answer": "", "messages": []}

        def failing_stream(*args, **kwargs):
            yield ((), "updates", {"jev": {"decision": decision}})
            raise RuntimeError("turn failed")

        record = MagicMock()
        with patch("langfuse.langchain.CallbackHandler", return_value=fake), \
             patch("llm.v2.agent.chain.get_graph", return_value=MagicMock(stream=failing_stream)), \
             patch.object(langfuse_tracing, "record_jev", record):
            with self.assertRaises(RuntimeError):
                list(chat_v2._frames({"messages": []}, run))
        record.assert_called_with(fake, decision)

        def cancellable_stream(*args, **kwargs):
            yield ((), "updates", {"jev": {"decision": decision}})
            yield ((), "messages", (__import__("langchain_core.messages", fromlist=["AIMessage"]).AIMessage("hi"), {"langgraph_node": "model"}))
            yield ((), "messages", (__import__("langchain_core.messages", fromlist=["AIMessage"]).AIMessage(" more"), {"langgraph_node": "model"}))

        record.reset_mock()
        run = {"answer": "", "messages": []}
        with patch("langfuse.langchain.CallbackHandler", return_value=fake), \
             patch("llm.v2.agent.chain.get_graph", return_value=MagicMock(stream=cancellable_stream)), \
             patch.object(langfuse_tracing, "record_jev", record):
            frames = chat_v2._frames({"messages": []}, run)
            next(frames)
            frames.close()
        record.assert_called_with(fake, decision)

    def test_failed_turn_without_keys_skips_jev_event(self):
        from llm.service import chat_v2

        run = {"answer": "", "messages": []}

        def failing_stream(*args, **kwargs):
            yield ((), "updates", {"jev": {"decision": {"allowed": False}}})
            raise RuntimeError("turn failed")

        with patch("llm.v2.agent.chain.get_graph", return_value=MagicMock(stream=failing_stream)), \
             patch.object(langfuse_tracing, "record_jev") as record:
            with self.assertRaises(RuntimeError):
                list(chat_v2._frames({"messages": []}, run))
        record.assert_not_called()


@override_settings(ROOT_URLCONF="config.urls")
class LangfuseFeedbackScoreTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ChatThread.setup()

    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        User = get_user_model()
        self.owner = User.objects.create_user(username="llmops-owner", password="test-only-password")
        self.session = ChatSession.objects.create(user=self.owner)
        self.thread = ChatThread(self.session.id)
        self.addCleanup(self.thread.delete)
        self.human = HumanMessage("q", id=str(uuid.uuid4()))
        self.answer = AIMessage(
            "a", id=str(uuid.uuid4()),
            response_metadata={"chain_version": "v2", "trace_id": "trace-xyz"},
        )
        self.thread.update(
            [self.human, self.answer],
            {self.human.id: {"status": "completed", "answer_id": self.answer.id}},
        )
        self.answer_no = self.thread.wire[self.answer.id]["id"]
        self.path = f"/api/v2/chat/sessions/{self.session.id}/feedback/"
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.owner)}")

    def test_up_down_sends_score_cancel_deletes(self):
        client = MagicMock()
        score_id = f"feedback-{self.session.id}-{self.answer.id}"
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            with self.captureOnCommitCallbacks(execute=True):
                up = self.client.put(self.path, {"message_id": self.answer_no, "rating": "up"}, format="json")
            self.assertEqual(up.status_code, 200)
            client.create_score.assert_called_with(
                name="user_feedback",
                value=1,
                trace_id="trace-xyz",
                score_id=score_id,
                comment="",
                data_type="NUMERIC",
            )
            with self.captureOnCommitCallbacks(execute=True):
                down = self.client.put(
                    self.path,
                    {"message_id": self.answer_no, "rating": "down", "reason": "incorrect", "comment": "no"},
                    format="json",
                )
            self.assertEqual(down.status_code, 200)
            kwargs = client.create_score.call_args.kwargs
            self.assertEqual(kwargs["value"], 0)
            self.assertEqual(kwargs["score_id"], score_id)
            self.assertIn("incorrect", kwargs["comment"])
            self.assertIn("no", kwargs["comment"])
            row = AnswerFeedback.objects.get()
            self.assertEqual(row.metadata.get("trace_id"), "trace-xyz")
            with self.captureOnCommitCallbacks(execute=True):
                cancel = self.client.put(self.path, {"message_id": self.answer_no, "rating": None}, format="json")
            self.assertEqual(cancel.status_code, 200)
            client.flush.assert_called()
            client.api.scores.delete.assert_called_with(score_id=score_id)

    def test_feedback_score_sync_runs_via_on_commit(self):
        client = MagicMock()
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.put(
                    self.path, {"message_id": self.answer_no, "rating": "up"}, format="json",
                )
                self.assertEqual(response.status_code, 200)
                client.create_score.assert_not_called()
            self.assertTrue(callbacks)
            for callback in callbacks:
                callback()
            client.create_score.assert_called()
            self.assertEqual(client.create_score.call_args.kwargs["trace_id"], "trace-xyz")

    def test_cancel_flushes_before_score_delete(self):
        client = MagicMock()
        order = []
        client.flush.side_effect = lambda: order.append("flush")
        client.api.scores.delete.side_effect = lambda **kwargs: order.append("delete")
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            langfuse_tracing.sync_feedback_score(
                session_id=self.session.id, answer_id=self.answer.id, trace_id=None, rating=None,
            )
        self.assertEqual(order, ["flush", "delete"])

    def test_langfuse_error_does_not_fail_feedback_save(self):
        with patch.object(langfuse_tracing, "configured", return_value=True), \
             patch.object(langfuse_tracing, "client", side_effect=RuntimeError("down")), \
             self.captureOnCommitCallbacks(execute=True):
            response = self.client.put(self.path, {"message_id": self.answer_no, "rating": "up"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(AnswerFeedback.objects.filter(answer_id=self.answer.id, rating="up").exists())


@override_settings(ROOT_URLCONF="config.urls")
class ExportFeedbackCandidatesTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ChatThread.setup()

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="export-owner", password="test-only-password")
        self.session = ChatSession.objects.create(user=self.owner)
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-up", message_id=1, rating="up",
            question="qu", answer="au", metadata={"version": "v2", "trace_id": "t-up"},
        )
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-down", message_id=2, rating="down",
            reason="incomplete", comment="more",
            question="qd", answer="ad",
            metadata={"version": "v2", "trace_id": "t-down"},
        )

    def test_export_down_only_needs_review_fields_no_secrets(self):
        with tempfile.NamedTemporaryFile("w+", suffix=".jsonl", delete=False) as tmp:
            path = tmp.name
        try:
            out = StringIO()
            call_command("export_feedback_candidates", "--output", path, stdout=out)
            lines = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
            self.assertEqual(len(lines), 1)
            row = lines[0]
            self.assertEqual(row["status"], "needs-review")
            self.assertEqual(row["rating"], "down")
            self.assertEqual(row["question"], "qd")
            self.assertEqual(row["answer"], "ad")
            self.assertEqual(row["reason"], "incomplete")
            self.assertEqual(row["comment"], "more")
            self.assertEqual(row["trace_id"], "t-down")
            self.assertEqual(row["version"], "v2")
            self.assertIn("created_at", row)
            self.assertIn("updated_at", row)
            dumped = json.dumps(row)
            self.assertNotIn("sk-", dumped)
            self.assertNotIn("SECRET", dumped)
            self.assertNotIn("password", dumped.lower())
        finally:
            os.unlink(path)


def _page(items, page=1, total_pages=1):
    return SimpleNamespace(data=list(items), meta=SimpleNamespace(page=page, total_pages=total_pages, total_items=len(items)))


def _scores(rows, cursor=None):
    return SimpleNamespace(data=list(rows), meta=SimpleNamespace(cursor=cursor, limit=100))


def _enable_langfuse():
    os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
    os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
    os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"


class QueueFeedbackReviewsTests(TestCase):
    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        _enable_langfuse()
        User = get_user_model()
        self.owner = User.objects.create_user(username="queue-owner", password="test-only-password")
        self.session = ChatSession.objects.create(user=self.owner)
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-up", message_id=1, rating="up",
            question="qu", answer="au", metadata={"version": "v2", "trace_id": "t-up"},
        )
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-down", message_id=2, rating="down",
            reason="incorrect", question="qd", answer="ad",
            metadata={"version": "v2", "trace_id": "t-down"},
        )
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-down-missing", message_id=3, rating="down",
            question="qm", answer="am", metadata={"version": "v2"},
        )

    def _client(self, queued=()):
        client = MagicMock()
        queue = SimpleNamespace(id="q-1", name="feedback-review")
        client.api.annotation_queues.list_queues.return_value = _page([queue])
        client.api.annotation_queues.list_queue_items.return_value = _page([
            SimpleNamespace(object_id=tid, object_type="TRACE", status="PENDING") for tid in queued
        ])
        client.api.score_configs.get.return_value = _page([
            SimpleNamespace(id="cfg-1", name="review_verdict"),
        ])
        return client

    def test_queues_down_with_trace_id_only_and_is_idempotent(self):
        client = self._client()
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("queue_feedback_reviews")
            created = client.api.annotation_queues.create_queue_item.call_args_list
            self.assertEqual(len(created), 1)
            kwargs = created[0].kwargs
            self.assertEqual(kwargs.get("object_id") or created[0].args[1], "t-down")
            object_type = kwargs.get("object_type")
            self.assertIn(str(object_type), ("TRACE", "AnnotationQueueObjectType.TRACE"))
            client.api.annotation_queues.create_queue_item.reset_mock()
            client.api.annotation_queues.list_queue_items.return_value = _page([
                SimpleNamespace(object_id="t-down", object_type="TRACE", status="PENDING"),
            ])
            call_command("queue_feedback_reviews")
            client.api.annotation_queues.create_queue_item.assert_not_called()

    def test_dry_run_does_not_create_queue_items(self):
        client = self._client()
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            out = StringIO()
            call_command("queue_feedback_reviews", "--dry-run", stdout=out)
        client.api.annotation_queues.create_queue.assert_not_called()
        client.api.annotation_queues.create_queue_item.assert_not_called()
        client.api.score_configs.create.assert_not_called()

    def test_creates_queue_and_score_config_when_missing(self):
        client = MagicMock()
        client.api.annotation_queues.list_queues.return_value = _page([])
        client.api.annotation_queues.create_queue.return_value = SimpleNamespace(id="q-new", name="feedback-review")
        client.api.annotation_queues.list_queue_items.return_value = _page([])
        client.api.score_configs.get.return_value = _page([])
        client.api.score_configs.create.return_value = SimpleNamespace(id="cfg-new", name="review_verdict")
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("queue_feedback_reviews")
        client.api.score_configs.create.assert_called()
        create_kwargs = client.api.score_configs.create.call_args.kwargs
        self.assertEqual(create_kwargs.get("name"), "review_verdict")
        labels = [getattr(c, "label", None) or (c.get("label") if isinstance(c, dict) else None)
                  for c in (create_kwargs.get("categories") or [])]
        self.assertEqual(sorted(labels), ["correct", "incorrect", "unsafe"])
        client.api.annotation_queues.create_queue.assert_called()
        self.assertEqual(client.api.annotation_queues.create_queue.call_args.kwargs.get("name"), "feedback-review")
        client.api.annotation_queues.create_queue_item.assert_called()


def _label_nothing(url, json=None, **kwargs):
    """모델이 아무것도 못 찾은 라벨러 응답."""
    return httpx.Response(200, json={"results": [[] for _ in json["texts"]]}, request=httpx.Request("POST", url))


class SyncReviewDatasetTests(TestCase):
    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        _enable_langfuse()
        pii = patch.dict(os.environ, {"LLMOPS_PII_URL": "http://127.0.0.1:8765"})
        pii.start()
        self.addCleanup(pii.stop)
        model = patch("httpx.post", side_effect=_label_nothing)
        self.model = model.start()
        self.addCleanup(model.stop)
        User = get_user_model()
        self.owner = User.objects.create_user(username="dataset-owner", password="test-only-password")
        self.session = ChatSession.objects.create(user=self.owner)
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-reviewed", message_id=1, rating="down",
            reason="incomplete", question="reviewed question", answer="model answer",
            metadata={"version": "v2", "trace_id": "t-reviewed"},
        )
        AnswerFeedback.objects.create(
            session=self.session, answer_id="a-pending", message_id=2, rating="down",
            reason="incorrect", question="pending question", answer="pending answer",
            metadata={"version": "v2", "trace_id": "t-pending"},
        )

    def _client(self, verdicts):
        client = MagicMock()
        client.api.annotation_queues.list_queues.return_value = _page([
            SimpleNamespace(id="q-1", name="feedback-review"),
        ])
        client.api.annotation_queues.list_queue_items.return_value = _page([
            SimpleNamespace(object_id="t-reviewed", object_type="TRACE", status="COMPLETED"),
            SimpleNamespace(object_id="t-pending", object_type="TRACE", status="PENDING"),
        ])

        def get_many(**kwargs):
            tid = kwargs.get("trace_id")
            verdict = verdicts.get(tid)
            rows = []
            if verdict:
                rows.append(SimpleNamespace(name="review_verdict", value=verdict, data_type="CATEGORICAL"))
            return _scores(rows)

        client.api.scores.get_many.side_effect = get_many
        client.api.datasets.get.return_value = SimpleNamespace(name="kbo-feedback-reviewed")
        return client

    def test_syncs_only_reviewed_traces_without_expected_output_and_is_idempotent(self):
        client = self._client({"t-reviewed": "incorrect"})
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("sync_review_dataset", pii_confirmed=True)
            calls = client.api.dataset_items.create.call_args_list
            self.assertEqual(len(calls), 1)
            kwargs = calls[0].kwargs
            self.assertEqual(kwargs["input"], "reviewed question")
            self.assertEqual(kwargs["metadata"]["verdict"], "incorrect")
            self.assertEqual(kwargs["metadata"]["reason"], "incomplete")
            self.assertEqual(kwargs["metadata"]["trace_id"], "t-reviewed")
            self.assertEqual(kwargs["metadata"]["version"], "v2")
            self.assertEqual(kwargs.get("id"), "reviewed-kbo-feedback-reviewed-t-reviewed")
            self.assertIsNone(kwargs.get("expected_output"))
            for call in client.api.scores.get_many.call_args_list:
                self.assertEqual(call.kwargs.get("source"), "ANNOTATION")
                self.assertEqual(call.kwargs.get("queue_id"), "q-1")
                self.assertEqual(call.kwargs.get("name"), "review_verdict")
            first_id = kwargs["id"]
            call_command("sync_review_dataset", pii_confirmed=True)
            self.assertEqual(client.api.dataset_items.create.call_count, 2)
            self.assertEqual(client.api.dataset_items.create.call_args.kwargs["id"], first_id)
            synced_ids = {c.kwargs.get("metadata", {}).get("trace_id") for c in client.api.dataset_items.create.call_args_list}
            self.assertEqual(synced_ids, {"t-reviewed"})
            self.assertNotIn("t-pending", synced_ids)

    def test_rejects_invalid_dataset_name_instead_of_swallowing_400(self):
        client = self._client({"t-reviewed": "incorrect"})
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            with self.assertRaises(CommandError):
                call_command("sync_review_dataset", dataset="bad/name", pii_confirmed=True)
        client.api.dataset_items.create.assert_not_called()

    def test_writes_nothing_without_the_pii_confirmation(self):
        client = self._client({"t-reviewed": "incorrect"})
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            with self.assertRaises(CommandError):
                call_command("sync_review_dataset")
        client.api.dataset_items.create.assert_not_called()

    def test_stores_the_masked_question(self):
        AnswerFeedback.objects.filter(answer_id="a-reviewed").update(question="010-1234-5678 로 알려 줘")
        client = self._client({"t-reviewed": "incorrect"})
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("sync_review_dataset", pii_confirmed=True)
        kwargs = client.api.dataset_items.create.call_args.kwargs
        self.assertEqual(kwargs["input"], "[전화번호] 로 알려 줘")
        self.assertEqual(kwargs["metadata"]["pii_status"], "가림")
        self.assertEqual(kwargs["metadata"]["pii_counts"], {"전화번호": 1})

    def _sync(self, client):
        out, err = StringIO(), StringIO()
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("sync_review_dataset", pii_confirmed=True, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_a_model_timeout_skips_that_item_and_keeps_going(self):
        def post(url, json=None, **kwargs):
            if json["texts"] == ["reviewed question"]:
                raise httpx.ReadTimeout("slow")
            return _label_nothing(url, json=json)

        self.model.side_effect = post
        client = self._client({"t-reviewed": "incorrect", "t-pending": "correct"})
        out, err = self._sync(client)
        self.assertEqual([call.kwargs["source_trace_id"] for call in client.api.dataset_items.create.call_args_list],
                         ["t-pending"])
        self.assertIn("synced 1 ", out)
        self.assertIn("건너뛴 대화 1개", err)

    def test_a_run_without_the_model_does_not_overwrite_the_masked_item(self):
        AnswerFeedback.objects.filter(answer_id="a-reviewed").update(question="010-1234-5678 로 알려 줘")
        client = self._client({"t-reviewed": "incorrect"})
        self._sync(client)
        self.assertEqual(client.api.dataset_items.create.call_args.kwargs["input"], "[전화번호] 로 알려 줘")
        with patch.dict(os.environ, {"LLMOPS_PII_URL": ""}):
            out, err = self._sync(client)
        self.assertEqual(client.api.dataset_items.create.call_count, 1)  # 원문(이름·주소 그대로)으로 덮지 않는다
        self.assertIn("synced 0 ", out)
        self.assertIn("건너뛴 대화 1개", err)

    def test_skips_unreviewed_queue_items(self):
        client = self._client({})
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("sync_review_dataset", pii_confirmed=True)
        client.api.dataset_items.create.assert_not_called()

    def test_get_many_requests_annotation_scores_for_queue_only(self):
        client = self._client({"t-reviewed": "incorrect"})
        with patch.object(langfuse_tracing, "client", return_value=client), \
             patch.object(langfuse_tracing, "configured", return_value=True):
            call_command("sync_review_dataset", pii_confirmed=True)
        self.assertTrue(client.api.scores.get_many.called)
        for call in client.api.scores.get_many.call_args_list:
            self.assertEqual(call.kwargs.get("source"), "ANNOTATION")
            self.assertEqual(call.kwargs.get("queue_id"), "q-1")
            self.assertEqual(call.kwargs.get("name"), "review_verdict")
            self.assertIn(call.kwargs.get("trace_id"), {"t-reviewed", "t-pending"})


class LangSmithOffTests(SimpleTestCase):
    def test_settings_turns_tracing_off_even_when_env_enables_it(self):
        # compose 가 개발자 .env 를 통째로 넘기므로 예전 TRACING=true 가 남아 있어도 꺼져야 한다.
        # langsmith 는 env 를 캐시하므로 새 프로세스에서 판정한다.
        names = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")
        code = "import config.settings\nfrom langsmith.utils import tracing_is_enabled\nassert tracing_is_enabled() is False"
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=60,
            env={**os.environ, **dict.fromkeys(names, "true"), "PYTHON_DOTENV_DISABLED": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
