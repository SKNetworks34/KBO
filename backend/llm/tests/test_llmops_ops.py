"""LLMOps ops: auth, webhook guard, alerts, anomalies, topics, PII mask."""
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.models import LlmopsAlertEvent, LlmopsAlertRule, LlmopsTopicCache
from llm.service import langfuse_tracing, llmops_ops
from llm.tests.test_llmops_admin import _Resp, _clear_langfuse_env, _enable, _obs


def _score(tid, value):
    return {"id": f"s-{tid}", "name": "user_feedback", "value": value, "subject": {"kind": "trace", "id": tid}}


@override_settings(ROOT_URLCONF="config.urls")
class LlmopsOpsApiTests(TestCase):
    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        User = get_user_model()
        self.staff = User.objects.create_user(username="ops-staff", password="x", is_staff=True)
        self.admin = User.objects.create_user(username="ops-admin", password="x", is_superuser=True)

    def member(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def test_auth_and_webhook_guard(self):
        path = "/api/admin/llmops/ops/rules/"
        for client in (APIClient(), self.member(self.staff)):
            self.assertIn(client.get(path).status_code, (401, 403))
        admin = self.member(self.admin)
        bad = [
            "http://hooks.example.com/x",
            "https://user:pass@hooks.example.com/x",
            "https://127.0.0.1/x",
            "https://10.0.0.1/x",
            "https://localhost/x",
            "https://hooks.example.com/x\n",
            "https://hooks.example.com/\x00x",
        ]
        for url in bad:
            response = admin.post(path, {
                "name": "비용", "metric": "hourly_cost", "period_hours": 1, "threshold": 1, "webhook_url": url,
            }, format="json")
            self.assertEqual(response.status_code, 400, url)
        with patch("llm.service.llmops_ops.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]):
            ok = admin.post(path, {
                "name": "비용", "metric": "hourly_cost", "period_hours": 1, "threshold": 1,
                "webhook_url": "https://hooks.example.com/services/T/B/X", "cooldown_minutes": 30,
            }, format="json")
        self.assertEqual(ok.status_code, 201, ok.data)
        listed = admin.get(path)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.data["results"][0]["name"], "비용")

    def test_rule_update_delete_and_history(self):
        admin = self.member(self.admin)
        rule = LlmopsAlertRule.objects.create(
            name="오류", metric="error_rate", period_hours=1, threshold=0.2,
            webhook_url="https://hooks.example.com/x", cooldown_minutes=60,
        )
        LlmopsAlertEvent.objects.create(rule=rule, metric_value=0.5, ok=False, detail="webhook HTTP 500")
        updated = admin.post(f"/api/admin/llmops/ops/rules/{rule.id}/", {"threshold": 0.3}, format="json")
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertEqual(updated.data["threshold"], 0.3)
        history = admin.get("/api/admin/llmops/ops/alerts/")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.data["results"][0]["ok"], False)
        deleted = admin.post(f"/api/admin/llmops/ops/rules/{rule.id}/", {"action": "delete"}, format="json")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(LlmopsAlertRule.objects.filter(pk=rule.id).exists())

    def _handler(self, observations, scores=None, fail=None):
        scores = scores or []

        def fake_get(url, params=None, auth=None, timeout=None):
            params = params or {}
            if fail:
                return _Resp(fail, {"message": "nope"})
            if url.endswith("/api/public/v2/observations"):
                rows = observations
                if params.get("parentObservationId") == "":
                    rows = [r for r in rows if not r.get("parentObservationId")]
                return _Resp(200, {"data": rows, "meta": {}})
            if url.endswith("/api/public/v3/scores"):
                return _Resp(200, {"data": scores, "meta": {}})
            return _Resp(404, {"message": url})

        return fake_get

    def test_anomaly_and_topics_and_http_error(self):
        _enable()
        admin = self.member(self.admin)
        observations = []
        scores = []
        base = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
        for day in range(9):
            stamp = (base + timedelta(days=day)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            tid = f"t{day}"
            cost = 10.0 if day == 8 else 1.0
            observations += [
                _obs(f"a{day}", tid, start=stamp, end=stamp, input='{"messages":[{"content":"잠실 주차 알려줘"}]}'),
                _obs(f"g{day}", tid, type="GENERATION", name="ChatOpenAI", parent=f"a{day}",
                     cost={"total": cost}, start=stamp, end=stamp),
            ]
            if day == 8:
                observations[-2]["level"] = "ERROR"
                scores.append(_score(tid, 0))
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=self._handler(observations, scores)):
            anomaly = admin.get("/api/admin/llmops/ops/anomalies/", {"from": "2026-12-17", "to": "2026-12-18", "metric": "cost", "multiplier": "2"})
            topics = admin.get("/api/admin/llmops/ops/topics/", {"from": "2026-12-18", "to": "2026-12-18", "limit": "10"})
        self.assertEqual(anomaly.status_code, 200, anomaly.data)
        flagged = [row for row in anomaly.data["days"] if row["anomaly"]]
        self.assertTrue(flagged)
        self.assertEqual(flagged[-1]["date"], "2026-12-18")
        self.assertEqual(topics.status_code, 200, topics.data)
        self.assertEqual(topics.data["method"], "keyword")
        self.assertTrue(topics.data["clusters"])
        self.assertTrue(topics.data["clusters"][0]["href"].startswith("/admin/llmops?trace_ids="))
        self.assertTrue(LlmopsTopicCache.objects.exists())
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=self._handler([], fail=500)):
            failed = admin.get("/api/admin/llmops/ops/anomalies/", {"from": "2026-12-17", "to": "2026-12-18"})
        self.assertEqual(failed.status_code, 502)
        self.assertNotEqual(failed.data.get("days"), [])
        self.assertIn("Langfuse HTTP 500", failed.data.get("detail", ""))
        dumped = json.dumps(anomaly.data)
        self.assertNotIn("sk-secret-test", dumped)

    def test_unconfigured_anomalies_are_503(self):
        admin = self.member(self.admin)
        response = admin.get("/api/admin/llmops/ops/anomalies/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data.get("configured"), False)


class LlmopsOpsServiceTests(TestCase):
    def test_keyword_cluster_and_webhook_literal(self):
        clusters = llmops_ops.cluster_keywords([
            {"trace_id": "a", "question": "잠실 주차 알려줘"},
            {"trace_id": "b", "question": "잠실 주차 요금"},
            {"trace_id": "c", "question": "우천 취소 기준"},
        ])
        parking = next(row for row in clusters if "잠실" in row["label"] or "주차" in row["label"])
        self.assertGreaterEqual(parking["size"], 2)
        self.assertIn("a", parking["href"])
        with self.assertRaises(llmops_ops.OpsError):
            llmops_ops.validate_webhook("https://192.168.0.1/hook")
        self.assertEqual(llmops_ops.validate_webhook("https://hooks.example.com/x"), "https://hooks.example.com/x")

    def test_alerts_cooldown_and_failure_history(self):
        _enable()
        self.addCleanup(_clear_langfuse_env)
        rule = LlmopsAlertRule.objects.create(
            name="비용", metric="hourly_cost", period_hours=1, threshold=0.01,
            webhook_url="https://hooks.example.com/x", cooldown_minutes=60,
        )
        observations = [
            _obs("a1", "t1"),
            _obs("g1", "t1", type="GENERATION", name="ChatOpenAI", parent="a1", cost={"total": 1.5}),
        ]

        def fake_get(url, params=None, auth=None, timeout=None):
            params = params or {}
            if url.endswith("/api/public/v2/observations"):
                rows = observations
                if params.get("parentObservationId") == "":
                    rows = [r for r in rows if not r.get("parentObservationId")]
                return _Resp(200, {"data": rows, "meta": {}})
            if url.endswith("/api/public/v3/scores"):
                return _Resp(200, {"data": [], "meta": {}})
            return _Resp(404, {"message": url})

        class Ok:
            status_code = 200

        class Boom:
            status_code = 500

        with patch("llm.service.langfuse_admin.httpx.get", side_effect=fake_get), \
                patch("llm.service.llmops_ops.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]), \
                patch("llm.service.llmops_ops.httpx.post", return_value=Ok()) as post:
            first = llmops_ops.evaluate_rule(rule)
            second = llmops_ops.evaluate_rule(rule)
        self.assertTrue(first["fired"])
        self.assertEqual(second["skipped"], "cooldown")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(LlmopsAlertEvent.objects.filter(ok=True).count(), 1)
        rule.events.all().delete()
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=fake_get), \
                patch("llm.service.llmops_ops.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]), \
                patch("llm.service.llmops_ops.httpx.post", return_value=Boom()):
            failed = llmops_ops.evaluate_rule(rule)
        self.assertFalse(failed["fired"])
        event = LlmopsAlertEvent.objects.get()
        self.assertFalse(event.ok)
        self.assertIn("500", event.detail)

    def test_topics_skip_embeddings_by_default(self):
        _enable()
        self.addCleanup(_clear_langfuse_env)
        observations = [
            _obs("a1", "t1", input='{"messages":[{"content":"잠실 주차"}]}', level="ERROR"),
        ]

        def fake_get(url, params=None, auth=None, timeout=None):
            if url.endswith("/api/public/v2/observations"):
                return _Resp(200, {"data": observations, "meta": {}})
            if url.endswith("/api/public/v3/scores"):
                return _Resp(200, {"data": [], "meta": {}})
            return _Resp(404, {"message": url})

        os.environ.pop("LLMOPS_TOPICS_EMBED", None)
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=fake_get), \
                patch("llm.v2.club.retrieval.embed_many", side_effect=AssertionError("embed")):
            payload = llmops_ops.topics({"from": "2026-12-20", "to": "2026-12-21", "embed": "1"}, refresh=True)
        self.assertEqual(payload["method"], "keyword")
        self.assertEqual(payload["count"], 1)

    def test_alert_command_runs(self):
        _enable()
        self.addCleanup(_clear_langfuse_env)
        with patch("llm.service.llmops_ops.run_alerts", return_value=[]):
            call_command("llmops_alerts")


class PiiMaskTests(TestCase):
    def test_patterns_and_safe_text(self):
        masked = langfuse_tracing.mask_pii(data={
            "input": "메일 user@example.com 전화 010-1234-5678 주민 900101-1234567 숫자 12345 날짜 2026-12-21",
            "nested": ["02-123-4567", 42, "hello"],
        })
        text = masked["input"]
        self.assertIn("[EMAIL]", text)
        self.assertIn("[PHONE]", text)
        self.assertIn("[RRN]", text)
        self.assertNotIn("user@example.com", text)
        self.assertNotIn("010-1234-5678", text)
        self.assertNotIn("900101-1234567", text)
        self.assertIn("12345", text)
        self.assertIn("2026-12-21", text)
        self.assertEqual(masked["nested"][1], 42)
        self.assertEqual(masked["nested"][2], "hello")
        self.assertEqual(masked["nested"][0], "[PHONE]")

    def test_mask_noop_without_keys(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        handler, config = langfuse_tracing.callback_config()
        self.assertIsNone(handler)
        self.assertEqual(config, {})
        langfuse_tracing._ensure_mask()
