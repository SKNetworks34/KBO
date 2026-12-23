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
def _via_request(fn):
    return lambda method, url, **kw: fn(url, **kw)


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

    def test_ratio_thresholds_stay_below_one_and_old_rows_stay_readable(self):
        admin = self.member(self.admin)
        path = "/api/admin/llmops/ops/rules/"
        base = {"name": "r", "period_hours": 1, "webhook_url": "https://hooks.example.com/x", "cooldown_minutes": 5}
        for metric in llmops_ops.RATIO_METRICS:
            for threshold in (-0.1, 1, 7):
                response = admin.post(path, {**base, "metric": metric, "threshold": threshold}, format="json")
                self.assertEqual(response.status_code, 400, (metric, threshold))
        for metric, threshold in (("error_rate", 0), ("jev_reject_rate", 0.999), ("p95_latency", 3000), ("hourly_cost", 5)):
            response = admin.post(path, {**base, "metric": metric, "threshold": threshold}, format="json")
            self.assertEqual(response.status_code, 201, (metric, threshold, response.data))
        old = LlmopsAlertRule.objects.create(name="옛", metric="error_rate", threshold=1, webhook_url="https://hooks.example.com/x")
        listed = admin.get(path)
        self.assertEqual(listed.status_code, 200, listed.data)
        self.assertEqual(next(row["threshold"] for row in listed.data["results"] if row["id"] == old.id), 1)

    def test_old_ratio_rule_can_be_renamed_or_disabled_but_not_changed_to_a_bad_value(self):
        old = LlmopsAlertRule.objects.create(name="옛", metric="error_rate", threshold=10, webhook_url="https://hooks.example.com/x")
        path = f"/api/admin/llmops/ops/rules/{old.id}/"
        admin = self.member(self.admin)
        saved = admin.post(path, {"name": "새 이름", "metric": "error_rate", "threshold": 10, "enabled": False}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual((saved.data["name"], saved.data["enabled"], saved.data["threshold"]), ("새 이름", False, 10))
        for change in ({"threshold": 11}, {"threshold": 10.000000001}, {"metric": "jev_reject_rate"}):
            self.assertEqual(admin.post(path, change, format="json").status_code, 400, change)

    def test_a_rule_with_history_keeps_its_metric(self):
        rule = LlmopsAlertRule.objects.create(name="느림", metric="p95_latency", threshold=4000, webhook_url="https://hooks.example.com/x")
        LlmopsAlertEvent.objects.create(rule=rule, metric_value=4200, ok=False, detail="webhook HTTP 500")
        path = f"/api/admin/llmops/ops/rules/{rule.id}/"
        admin = self.member(self.admin)
        refused = admin.post(path, {"metric": "error_rate", "threshold": 0.2}, format="json")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("이력", refused.data["detail"])
        self.assertEqual(admin.post(path, {"metric": "p95_latency", "threshold": 5000}, format="json").status_code, 200)
        rule.events.all().delete()
        self.assertEqual(admin.post(path, {"metric": "error_rate", "threshold": 0.2}, format="json").status_code, 200)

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
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(observations, scores))):
            anomaly = admin.get("/api/admin/llmops/ops/anomalies/", {"from": "2026-12-17", "to": "2026-12-18", "metric": "cost", "multiplier": "2"})
            topics = admin.get("/api/admin/llmops/ops/topics/", {"from": "2026-12-18", "to": "2026-12-18", "limit": "10"})
        self.assertEqual(anomaly.status_code, 200, anomaly.data)
        flagged = [row for row in anomaly.data["days"] if row["anomaly"]]
        self.assertTrue(flagged)
        self.assertEqual(flagged[-1]["date"], "2026-12-18")
        self.assertEqual(topics.status_code, 200, topics.data)
        self.assertEqual(topics.data["method"], "keyword")
        self.assertTrue(topics.data["clusters"])
        self.assertTrue(topics.data["clusters"][0]["href"].startswith("/admin/llmops?tab=traces&trace_ids="))
        cached = LlmopsTopicCache.objects.get()
        cached.payload["clusters"][0]["href"] = "/admin/llmops?trace_ids=old"
        cached.save()
        again = admin.get("/api/admin/llmops/ops/topics/", {"from": "2026-12-18", "to": "2026-12-18", "limit": "10"})
        self.assertTrue(again.data["cached"])
        self.assertEqual(again.data["clusters"][0]["href"], topics.data["clusters"][0]["href"])
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler([], fail=500))):
            failed = admin.get("/api/admin/llmops/ops/anomalies/", {"from": "2026-12-17", "to": "2026-12-18"})
        self.assertEqual(failed.status_code, 502)
        self.assertNotEqual(failed.data.get("days"), [])
        self.assertIn("Langfuse HTTP 500", failed.data.get("detail", ""))
        dumped = json.dumps(anomaly.data)
        self.assertNotIn("sk-secret-test", dumped)

    def test_days_without_traces_do_not_flag_normal_cost(self):
        _enable()
        observations = []
        for day in (15, 18, 20):
            stamp = f"2026-12-{day}T03:00:00.000Z"
            observations += [
                _obs(f"r{day}", f"t{day}", start=stamp, end=stamp),
                _obs(f"g{day}", f"t{day}", type="GENERATION", name="ChatOpenAI", parent=f"r{day}",
                     cost={"total": 1.0}, start=stamp, end=stamp),
            ]
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(observations))):
            response = self.member(self.admin).get("/api/admin/llmops/ops/anomalies/", {
                "from": "2026-12-15T00:00:00+09:00", "to": "2026-12-20T23:59:59.999+09:00", "metric": "cost"})
        days = {row["date"][8:]: (row["value"], row["median_7d"], row["anomaly"]) for row in response.data["days"]}
        self.assertEqual(days["15"], (1.0, None, False))  # 비교할 날이 없다
        self.assertEqual(days["19"], (None, 1.0, False))  # 대화가 없는 날은 0원이 아니라 값 없음
        self.assertEqual(days["20"], (1.0, 1.0, False))  # 비어 있던 날이 중앙값을 0으로 끌어내리지 않는다
        self.assertEqual(response.data["anomalies"], [])

    def test_anomaly_days_follow_kst(self):
        _enable()
        stamp = "2026-12-20T15:30:00.000Z"  # 2026-12-21 00:30 KST
        observations = [_obs("a", "t", start=stamp, end=stamp)]
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(observations, []))):
            response = self.member(self.admin).get("/api/admin/llmops/ops/anomalies/", {"from": "2026-12-20T00:00:00+09:00", "to": "2026-12-21T23:59:59.999+09:00"})
        self.assertEqual([(row["date"], row["traces"]) for row in response.data["days"]], [("2026-12-20", 0), ("2026-12-21", 1)])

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

        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(fake_get)), \
                patch("llm.service.llmops_ops.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]), \
                patch("llm.service.llmops_ops.send_webhook", return_value=200) as post:
            first = llmops_ops.evaluate_rule(rule)
            second = llmops_ops.evaluate_rule(rule)
        self.assertTrue(first["fired"])
        self.assertEqual(second["skipped"], "cooldown")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(LlmopsAlertEvent.objects.filter(ok=True).count(), 1)
        rule.events.all().delete()
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(fake_get)), \
                patch("llm.service.llmops_ops.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]), \
                patch("llm.service.llmops_ops.send_webhook", side_effect=llmops_ops.OpsError("webhook HTTP 500", 502)):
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
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(fake_get)), \
                patch("llm.v2.club.retrieval.embed_many", side_effect=AssertionError("embed")):
            payload = llmops_ops.topics({"from": "2026-12-20", "to": "2026-12-21", "embed": "1"}, refresh=True)
        self.assertEqual(payload["method"], "keyword")
        self.assertEqual(payload["count"], 1)

    def test_embedding_budget_uses_ledger_not_cache_rows(self):
        items = [{"trace_id": "t1", "question": "잠실 주차"}, {"trace_id": "t2", "question": "예매"}]
        os.environ["LLMOPS_TOPICS_EMBED"] = "1"
        self.addCleanup(os.environ.pop, "LLMOPS_TOPICS_EMBED", None)
        params = {"from": "2026-12-20", "to": "2026-12-21", "embed": "1"}
        with patch.object(llmops_ops, "_topic_items", return_value=(items, False)), \
                patch.object(llmops_ops, "cluster_embed", return_value=([], 2)), patch.object(llmops_ops, "EMBED_DAILY_CAP", 3):
            llmops_ops.topics(params, refresh=True)
            llmops_ops.LlmopsTopicCache.objects.all().delete()  # replacing the cache row must not reset the cap
            with self.assertRaises(llmops_ops.OpsError):
                llmops_ops.topics(params, refresh=True)

    def test_webhook_text_uses_korean_names_and_screen_units(self):
        cases = (
            ("error_rate", 0.07, 0.125, "오류율 12.5% > 기준 7%"),
            ("p95_latency", 3000, 4200, "느린 응답 4.2초 > 기준 3초"),
            ("hourly_cost", 0.00001, 1.5, "시간당 비용 $1.5 > 기준 $0.00001"),
            ("p95_latency", 12000, 12004, "느린 응답 12.004초 > 기준 12초"),  # 4자리면 "12초 > 기준 12초"
        )
        for metric, threshold, value, expected in cases:
            rule = LlmopsAlertRule.objects.create(name="r", metric=metric, period_hours=2, threshold=threshold,
                                                  webhook_url="https://hooks.example.com/x")
            sent = []
            with patch("llm.service.llmops_ops.window_metrics", return_value={metric: value, "truncated": False}), \
                    patch("llm.service.llmops_ops.send_webhook", side_effect=lambda url, text: sent.append(text) or 200):
                llmops_ops.evaluate_rule(rule)
            self.assertEqual(sent, [f"[LLMOps] r: {expected} (최근 2시간)"])

    def test_alert_command_runs(self):
        _enable()
        self.addCleanup(_clear_langfuse_env)
        with patch("llm.service.llmops_ops.run_alerts", return_value=[]):
            call_command("llmops_alerts")


class WebhookPinTests(TestCase):
    def _send(self, infos, url="https://hooks.example.com/x"):
        calls = {}

        class Client:
            def __init__(self, **kw):
                calls["init"] = kw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, target, **kw):
                calls["url"], calls["kw"] = target, kw
                return type("R", (), {"status_code": 200})()

        with patch("llm.service.llmops_ops.socket.getaddrinfo", return_value=infos) as resolver, \
                patch("llm.service.llmops_ops.httpx.Client", Client):
            status = llmops_ops.send_webhook(url, "hi")
        return status, resolver, calls

    def test_connects_to_validated_ip_once(self):
        status, resolver, calls = self._send([(0, 0, 0, "", ("8.8.8.8", 443))])
        self.assertEqual(status, 200)
        self.assertEqual(resolver.call_count, 1)
        self.assertEqual(calls["url"], "https://8.8.8.8/x")
        self.assertEqual(calls["kw"]["headers"]["Host"], "hooks.example.com")
        self.assertEqual(calls["kw"]["extensions"]["sni_hostname"], "hooks.example.com")
        self.assertFalse(calls["init"]["follow_redirects"])

    def test_private_resolution_is_rejected(self):
        with self.assertRaises(llmops_ops.OpsError):
            self._send([(0, 0, 0, "", ("8.8.8.8", 443)), (0, 0, 0, "", ("10.0.0.5", 443))])

    def test_bad_idna_is_ops_error(self):
        for url in ("https://a..b/", "https://" + "a" * 70 + ".com/"):
            with self.assertRaises(llmops_ops.OpsError, msg=url):
                llmops_ops.validate_webhook(url)

    def test_rule_dict_masks_webhook_and_blank_keeps_existing(self):
        rule = LlmopsAlertRule.objects.create(
            name="r", metric="hourly_cost", period_hours=1, threshold=1,
            webhook_url="https://hooks.example.com/services/SECRET", cooldown_minutes=5,
        )
        shown = llmops_ops.rule_dict(rule)["webhook_url"]
        self.assertEqual(shown, "https://hooks.example.com/…")
        parsed = llmops_ops.parse_rule({"webhook_url": ""}, rule)
        self.assertEqual(parsed["webhook_url"], rule.webhook_url)

    def test_truncated_marks_alert_text(self):
        rule = LlmopsAlertRule.objects.create(
            name="r", metric="hourly_cost", period_hours=1, threshold=0.01,
            webhook_url="https://hooks.example.com/x", cooldown_minutes=5,
        )
        snap = {"hourly_cost": 5, "truncated": True}
        sent = []
        with patch("llm.service.llmops_ops.window_metrics", return_value=snap), \
                patch("llm.service.llmops_ops.send_webhook", side_effect=lambda u, t: sent.append(t) or 200):
            llmops_ops.evaluate_rule(rule)
        self.assertIn("표본 상한 도달", sent[0])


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

    def test_foreign_ids_and_dotted_phones_but_not_decimals_dates_or_versions(self):
        self.assertEqual(
            langfuse_tracing.mask_pii(data="900101-5123456 9001018234567 010.1234.5678 02.123.4567 +82.10.1234.5678."),
            "[RRN] [RRN] [PHONE] [PHONE] [PHONE].")
        safe = ("승률 0.9001015123456, 원주율 3.14159265358979, 2026.12.23, 12.23.2026, 10.0.1234.5678, "
                "v1.010.1234.5678, 127.0.0.1, 관중 23,750명")
        self.assertEqual(langfuse_tracing.mask_pii(data=safe), safe)

    def test_objects_are_serialized_then_masked(self):
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from pydantic import BaseModel

        class Box(BaseModel):
            note: str

        secret = "010-1234-5678 a@b.com 900101-1234567"
        masked = langfuse_tracing.mask_pii(data={
            "messages": [
                HumanMessage(secret, id="m1"),
                AIMessage(secret, id="m2"),
                ToolMessage(secret, tool_call_id="c1", id="m3"),
            ],
            "box": Box(note=secret),
            "deep": {"x": [{"y": Box(note=secret)}]},
            "keep": "점수 3:2 2026-12-21 15,000원",
        })
        dumped = json.dumps(masked, ensure_ascii=False)
        for raw in ("010-1234-5678", "a@b.com", "900101-1234567"):
            self.assertNotIn(raw, dumped)
        self.assertEqual(dumped.count("[PHONE]"), 5)
        self.assertEqual(masked["keep"], "점수 3:2 2026-12-21 15,000원")

    def test_unserializable_object_is_replaced(self):
        class Bad:
            def __repr__(self):
                return "010-1234-5678"

        with patch("llm.service.langfuse_tracing.json.dumps", side_effect=TypeError("x")):
            masked = langfuse_tracing.mask_pii(data={"o": Bad()})
        self.assertNotIn("010-1234-5678", json.dumps(masked))

    def test_mask_noop_without_keys(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        handler, config = langfuse_tracing.callback_config()
        self.assertIsNone(handler)
        self.assertEqual(config, {})
        langfuse_tracing._ensure_mask()
