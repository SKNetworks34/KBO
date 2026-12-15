"""Langfuse MVP: 키 없을 때 no-op, 키 있을 때 trace/score/export (모델 호출 없음)."""
import json
import os
import tempfile
import uuid
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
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
