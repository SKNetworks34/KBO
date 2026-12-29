"""Admin LLMOps Langfuse proxy: auth, 503, aggregation, HTTP errors, secret redaction."""
import json
import os
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.service import langfuse_admin, llmops_agents


def _clear_langfuse_env():
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_PUBLIC_URL"):
        os.environ.pop(key, None)


def _enable():
    os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
    os.environ["LANGFUSE_SECRET_KEY"] = "sk-secret-test"
    os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
    os.environ["LANGFUSE_PUBLIC_URL"] = "http://localhost:3100"


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.content = b"{}" if payload is not None else b""

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _via_request(fn):
    return lambda method, url, **kw: fn(url, **kw)


def _obs(oid, trace, **extra):
    row = {
        "id": oid, "traceId": trace, "type": extra.get("type", "CHAIN"), "name": extra.get("name", "LangGraph"),
        "startTime": extra.get("start", "2026-12-20T15:00:00.000Z"),
        "endTime": extra.get("end", "2026-12-20T15:00:01.000Z"),
        "parentObservationId": extra.get("parent"), "level": extra.get("level", "DEFAULT"),
        "input": extra.get("input", '{"messages":[{"content":"오늘 순위?"}]}'),
        "output": extra.get("output"), "model": extra.get("model"),
        "usageDetails": extra.get("usage") or {}, "costDetails": extra.get("cost") or {},
        "metadata": extra.get("metadata") or {}, "projectId": "kbo-chat",
        "userId": "guest:abc", "sessionId": "sess-1", "promptName": extra.get("promptName", ""),
        "promptVersion": extra.get("promptVersion"), "statusMessage": extra.get("status", ""),
        "isRootObservation": extra.get("parent") is None,
    }
    return row


def _classifier(trace, guard=0.9, nouls=None, output=None):
    answers = {"guard": {"choice": "PASS" if guard >= 0.5 else "NON_PASS", "probabilities": {"PASS": guard, "NON_PASS": 1 - guard}}}
    answers.update({name: {"noul": value} for name, value in (nouls or {}).items()})
    return _obs(f"{trace}-jev-model", trace, name="TypeSafeClassifier", parent=f"{trace}-graph",
                output=json.dumps({"answers": answers}) if output is None else output)


@override_settings(ROOT_URLCONF="config.urls")
class LlmopsAdminApiTests(TestCase):
    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        User = get_user_model()
        self.staff = User.objects.create_user(username="llmops-staff", password="x", is_staff=True)
        self.admin = User.objects.create_user(username="llmops-admin", password="x", is_superuser=True)
        self.path = "/api/admin/llmops/overview/"

    def member(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def test_long_range_hourly_metrics_stay_within_the_row_limit(self):
        queries = []

        def fake_get(path, params):
            queries.append(json.loads(params["query"]))
            return {"data": [{"time_dimension": queries[-1]["fromTimestamp"]}]}

        start, end = langfuse_admin.period({"from": "2026-09-01T00:00:00+09:00", "to": "2026-11-29T23:59:59.999+09:00"})
        with patch("llm.service.langfuse_admin._get", side_effect=fake_get):
            rows = langfuse_admin._metrics("observations", [{"measure": "count", "aggregation": "count"}], start, end, granularity="hour")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(query["config"]["row_limit"] <= 1000 for query in queries))
        self.assertEqual(
            [(query["fromTimestamp"], query["toTimestamp"]) for query in queries],
            [("2026-08-31T15:00:00.000Z", "2026-09-30T14:59:59.999Z"),
             ("2026-09-30T15:00:00.000Z", "2026-10-30T14:59:59.999Z"),
             ("2026-10-30T15:00:00.000Z", "2026-11-29T14:59:59.999Z")],
        )

    def test_auth_and_unconfigured(self):
        for path in (self.path, "/api/admin/llmops/agents/", "/api/admin/llmops/classifier/"):
            for client in (APIClient(), self.member(self.staff)):
                self.assertIn(client.get(path).status_code, (401, 403), path)
            response = self.member(self.admin).get(path)
            self.assertEqual(response.status_code, 503, path)
            self.assertEqual(response.data.get("configured"), False)
            self.assertNotIn("sk-secret-test", json.dumps(response.data))

    def _handler(self, observations, scores=None, queues=None, metrics=None, fail=None):
        scores = scores or []
        queues = queues if queues is not None else [{"id": "q1", "name": "feedback-review"}]
        metrics = metrics or {}

        def fake_get(url, params=None, auth=None, timeout=None):
            params = params or {}
            if fail:
                return _Resp(fail, {"message": "nope"})
            if url.endswith("/api/public/v2/metrics"):
                query = json.loads(params.get("query") or "{}")
                key = (query.get("view"), tuple((m["measure"], m["aggregation"]) for m in query.get("metrics") or []),
                       tuple(d.get("field") for d in query.get("dimensions") or []),
                       tuple((f.get("column"), f.get("value")) for f in query.get("filters") or []))
                if key in metrics:
                    return _Resp(200, {"data": metrics[key]})
                view = query.get("view")
                measures = [m["measure"] for m in query.get("metrics") or []]
                dims = [d.get("field") for d in query.get("dimensions") or []]
                filters = query.get("filters") or []
                if query.get("timeDimension"):
                    self.assertEqual(query["timeDimension"], {"granularity": "hour"})
                    if "usageByType" in measures:
                        return _Resp(200, {"data": [
                            {"time_dimension": "2026-12-20T15:00:00Z", "usageType": "input_cache_read", "sum_usageByType": 40},
                        ]})
                    if filters:
                        return _Resp(200, {"data": [{"time_dimension": "2026-12-20T15:00:00Z", "count_count": 1}]})
                    return _Resp(200, {"data": [
                        {"time_dimension": "2026-12-20T14:00:00Z", "uniq_traceId": 0, "sum_totalTokens": 0, "sum_totalCost": None},
                        {"time_dimension": "2026-12-20T15:00:00Z", "uniq_traceId": 2, "sum_totalTokens": 90, "sum_totalCost": 0.4, "sum_inputTokens": 80},
                        {"time_dimension": "2026-12-20T16:00:00Z", "uniq_traceId": 1, "sum_totalTokens": 30, "sum_totalCost": 0.1, "sum_inputTokens": 20},
                    ]})
                if view == "observations" and "usageByType" in measures:
                    return _Resp(200, {"data": [
                        {"usageType": "input", "sum_usageByType": 60},
                        {"usageType": "input_cache_read", "sum_usageByType": 40},
                        {"usageType": "input_cache_creation", "sum_usageByType": 7},
                        {"usageType": "output", "sum_usageByType": 10},
                        {"usageType": "output_reasoning", "sum_usageByType": 3},
                        {"usageType": "total", "sum_usageByType": 120},
                    ]})
                if view == "observations" and dims == ["providedModelName"]:
                    return _Resp(200, {"data": [{"providedModelName": "gpt-test", "sum_totalCost": 0.5, "sum_totalTokens": 110, "count_count": 2}]})
                if view == "observations" and filters and filters[0].get("value") == "GENERATION":
                    return _Resp(200, {"data": [{"count_count": 2}]})
                if view == "observations" and filters and filters[0].get("value") == "ERROR":
                    return _Resp(200, {"data": [{"count_count": 1}]})
                if view == "scores-numeric":
                    return _Resp(200, {"data": [{"name": "user_feedback", "count_count": 2, "sum_value": 1}]})
                return _Resp(200, {"data": [{
                    "count_count": 6, "uniq_traceId": 3, "sum_inputTokens": 107, "sum_outputTokens": 13,
                    "sum_totalTokens": 120, "sum_totalCost": 0.5,
                }]})
            if url.endswith("/api/public/v2/observations"):
                rows = observations
                if params.get("traceId"):
                    rows = [r for r in rows if r["traceId"] == params["traceId"]]
                if params.get("level"):
                    rows = [r for r in rows if r.get("level") == params["level"]]
                if params.get("parentObservationId") == "":
                    rows = [r for r in rows if not r.get("parentObservationId")]
                return _Resp(200, {"data": rows, "meta": {}})
            if url.endswith("/api/public/v3/scores"):
                rows = scores
                if params.get("traceId"):
                    rows = [s for s in rows if (s.get("subject") or {}).get("id") == params["traceId"]]
                return _Resp(200, {"data": rows, "meta": {}})
            if url.endswith("/api/public/annotation-queues"):
                return _Resp(200, {"data": queues, "meta": {"page": 1, "totalPages": 1}})
            if "/annotation-queues/" in url and url.endswith("/items"):
                return _Resp(200, {"data": [{"id": "i1", "status": "PENDING", "objectId": "t3"}], "meta": {"page": 1, "totalPages": 1}})
            if url.endswith("/api/public/v2/prompts"):
                return _Resp(200, {"data": [], "meta": {"page": 1, "totalPages": 0}})
            return _Resp(404, {"message": url})

        return fake_get

    def _sample(self):
        return [
            _obs("a1", "t1", start="2026-12-20T15:00:00.000Z", end="2026-12-20T15:00:00.100Z"),
            _obs("a2", "t1", type="GENERATION", name="ChatOpenAI", parent="a1", model="gpt-test",
                 usage={"input": 20, "output": 4, "output_reasoning": 1, "total": 45, "input_cache_read": 20, "input_cache_creation": 3},
                 cost={"total": 0.2}, start="2026-12-20T15:00:00.010Z", end="2026-12-20T15:00:00.090Z"),
            _obs("a3", "t1", type="EVENT", name="jev_decision", parent="a1", metadata={"allowed": True, "capabilities": ["standings"]},
                 start="2026-12-20T15:00:00.000Z", end="2026-12-20T15:00:00.000Z"),
            _obs("b1", "t2", start="2026-12-20T15:01:00.000Z", end="2026-12-20T15:01:00.200Z"),
            _obs("b2", "t2", type="GENERATION", name="ChatOpenAI", parent="b1", model="gpt-test",
                 usage={"input": 20, "output": 3, "output_reasoning": 2, "total": 45, "input_cache_read": 20, "input_cache_creation": 4},
                 cost={"total": 0.2}, start="2026-12-20T15:01:00.010Z", end="2026-12-20T15:01:00.180Z"),
            _obs("b3", "t2", type="EVENT", name="jev_decision", parent="b1", metadata={"allowed": True, "capabilities": ["nearby_places"]},
                 start="2026-12-20T15:01:00.000Z", end="2026-12-20T15:01:00.000Z"),
            _obs("c1", "t3", start="2026-12-20T15:02:00.000Z", end="2026-12-20T15:02:01.000Z", level="ERROR"),
            _obs("c2", "t3", type="EVENT", name="jev_decision", parent="c1", metadata={"allowed": False, "capabilities": []},
                 start="2026-12-20T15:02:00.000Z", end="2026-12-20T15:02:00.000Z", level="ERROR", status="blocked"),
        ]

    def test_overview_aggregates_cache_p95_jev_and_hides_secret(self):
        _enable()
        admin = self.member(self.admin)
        scores = [
            {"id": "s1", "name": "user_feedback", "value": 1, "subject": {"kind": "trace", "id": "t1"}},
            {"id": "s2", "name": "user_feedback", "value": 0, "subject": {"kind": "trace", "id": "t2"}},
        ]
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(self._sample(), scores))):
            response = admin.get(self.path, {"from": "2026-12-20", "to": "2026-12-21"})
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual(data["traces"], 3)
        self.assertEqual(data["llm_calls"], 2)
        self.assertEqual(data["input_tokens"], 107)
        self.assertEqual(data["cache_tokens"], 40)
        self.assertEqual(data["cache_creation_tokens"], 7)
        self.assertEqual(data["cache_ratio"], round(40 / 107, 4))
        # 입력 단가가 추적에 없으면 금액은 지어내지 않고 호출 수만 센다.
        self.assertEqual(data["cache_saving"], {"saved": None, "calls": 0, "skipped": 2})
        self.assertEqual(data["latency_p95_ms"], 1000)
        self.assertEqual(data["jev_rejected"], 1)
        self.assertEqual(data["jev_reject_rate"], round(1 / 3, 4))
        self.assertEqual(data["thumbs_up"], 1)
        self.assertEqual(data["thumbs_down"], 1)
        self.assertEqual(data["review_queue_pending"], 1)
        dumped = json.dumps(data)
        self.assertNotIn("sk-secret-test", dumped)
        self.assertNotIn("pk-test", dumped)
        self.assertTrue(data["langfuse_url"].startswith("http://localhost:3100"))

    def test_overview_errors_count_conversations_like_the_error_list(self):
        _enable()
        admin = self.member(self.admin)
        level = (("level", "ERROR"),)  # 표본의 t3 은 오류 단계가 2개인 대화 1건
        metrics = {("observations", (("count", "count"),), (), level): [{"count_count": 2}],
                   ("observations", (("traceId", "uniq"),), (), level): [{"uniq_traceId": 1}]}
        period = {"from": "2026-12-20", "to": "2026-12-21"}
        with patch("llm.service.langfuse_admin.httpx.request",
                   side_effect=_via_request(self._handler(self._sample(), metrics=metrics))):
            errors = admin.get(self.path, period).data["errors"]
            listed = admin.get("/api/admin/llmops/traces/", {**period, "error": "true"}).data["results"]
        self.assertEqual([row["trace_id"] for row in listed], ["t3"])
        self.assertEqual(errors, len(listed))

    def test_aggregated_cache_reads_add_up_the_keys_of_different_calls(self):
        _enable()
        admin = self.member(self.admin)
        usage = [{"time_dimension": "2026-12-20T15:00:00Z", "usageType": key, "sum_usageByType": value}
                 for key, value in (("input_cache_read", 30), ("input_cached_tokens", 20))]
        metrics = {("observations", (("usageByType", "sum"),), ("usageType",), ()): usage}
        with patch("llm.service.langfuse_admin.httpx.request",
                   side_effect=_via_request(self._handler(self._sample(), metrics=metrics))):
            data = admin.get(self.path, {"from": "2026-12-20", "to": "2026-12-21"}).data
        self.assertEqual((data["cache_tokens"], data["cache_ratio"]), (50, round(50 / 107, 4)))
        ratios = {point["t"][:13]: point["cache_ratio"] for point in data["series"]}
        self.assertEqual(ratios["2026-12-21T00"], 0.625)

    def test_overview_without_input_tokens_has_no_cache_ratio(self):
        _enable()
        admin = self.member(self.admin)
        totals = ("observations", (("count", "count"), ("traceId", "uniq"), ("inputTokens", "sum"), ("outputTokens", "sum"),
                                   ("totalTokens", "sum"), ("totalCost", "sum")), (), ())
        with patch("llm.service.langfuse_admin.httpx.request",
                   side_effect=_via_request(self._handler([], metrics={totals: [{}]}))):
            data = admin.get(self.path, {"from": "2026-12-20", "to": "2026-12-21"}).data
        self.assertIsNone(data["cache_ratio"])

    def test_overview_series_hourly_and_daily_kst(self):
        _enable()
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(self._sample(), []))):
            hourly = admin.get(self.path, {"from": "2026-12-20T00:00:00Z", "to": "2026-12-21T00:00:00Z"}).data["series"]
            daily = admin.get(self.path, {"from": "2026-12-19", "to": "2026-12-21"}).data["series"]
        # 15:00Z = 00:00 KST on 12-21; zero-count hour 14:00Z is kept as a point.
        self.assertEqual([p["t"] for p in hourly], ["2026-12-20T23:00:00+09:00", "2026-12-21T00:00:00+09:00", "2026-12-21T01:00:00+09:00"])
        self.assertEqual((hourly[1]["traces"], hourly[1]["tokens"], hourly[1]["errors"]), (2, 90, 1))
        self.assertEqual(hourly[1]["p95_latency_ms"], 1000)
        self.assertNotIn("p95_latency_ms", hourly[0])
        self.assertEqual([p["t"] for p in daily], ["2026-12-20T00:00:00+09:00", "2026-12-21T00:00:00+09:00"])
        self.assertEqual((daily[1]["traces"], daily[1]["cost"]), (3, 0.5))
        self.assertEqual([p["cache_ratio"] for p in hourly], [None, 0.5, 0.0])
        self.assertEqual([p["cache_ratio"] for p in daily], [None, 0.4])

    def test_series_cache_ratio_sums_tokens_instead_of_averaging_ratios(self):
        def metrics(view, wanted, start, end, dimensions=None, filters=None, granularity=None):
            if filters:
                return []
            if dimensions:  # 15:00Z 는 90/100, 16:00Z 는 0/900. 비율 평균이면 0.45 가 된다.
                return [{"time_dimension": "2026-12-20T15:00:00Z", "usageType": "input_cached_tokens", "sum_usageByType": 90},
                        {"time_dimension": "2026-12-20T16:00:00Z", "usageType": "input", "sum_usageByType": 900}]
            return [{"time_dimension": f"2026-12-20T{hour}:00:00Z", "sum_inputTokens": tokens}
                    for hour, tokens in (("14", 0), ("15", 100), ("16", 900))]

        start, end = langfuse_admin.period({"from": "2026-12-19", "to": "2026-12-22"})
        with patch.object(langfuse_admin, "_metrics", side_effect=metrics):
            points = langfuse_admin._series(start, end, [])
        self.assertEqual([(p["t"][:10], p["cache_ratio"]) for p in points], [("2026-12-20", None), ("2026-12-21", 0.09)])

    def test_hourly_dimension_queries_stay_within_the_row_limit(self):
        queries = []

        def fake_get(path, params):
            queries.append(json.loads(params["query"]))
            return {"data": []}

        start, end = langfuse_admin.period({"from": "2026-11-01T00:00:00+09:00", "to": "2026-11-30T23:59:59.999+09:00"})
        with patch("llm.service.langfuse_admin._get", side_effect=fake_get):
            langfuse_admin._metrics("observations", [{"measure": "usageByType", "aggregation": "sum"}], start, end,
                                    dimensions=[{"field": "usageType"}], granularity="hour")
        self.assertEqual(len(queries), 6)  # 30일을 5일씩
        self.assertTrue(all(query["config"]["row_limit"] <= 1000 for query in queries))

    def test_period_starts_in_2020_or_later_and_spans_at_most_366_days(self):
        _enable()
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler([]))):
            for bad in ({"from": "2019-12-31", "to": "2020-01-31"}, {"from": "2025-01-01", "to": "2026-01-02"}):
                response = admin.get(self.path, bad)
                self.assertEqual(response.status_code, 400, bad)
                self.assertIn("366일", response.data["detail"])
            for good in ({"from": "2020-01-01T00:00:00+09:00", "to": "2020-01-31"},
                         {"from": "2025-01-01", "to": "2026-01-01"}):
                self.assertEqual(admin.get(self.path, good).status_code, 200, good)

    def test_http_error_is_not_zeroed(self):
        _enable()
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler([], fail=500))):
            response = admin.get(self.path)
        self.assertEqual(response.status_code, 502)
        self.assertNotEqual(response.data.get("traces"), 0)
        self.assertIn("Langfuse HTTP 500", response.data.get("detail", ""))

    def test_trace_detail_and_logs(self):
        _enable()
        admin = self.member(self.admin)
        sample = self._sample()
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample, [
            {"id": "s1", "name": "user_feedback", "value": 1, "dataType": "NUMERIC", "subject": {"kind": "trace", "id": "t1"}},
        ]))):
            detail = admin.get("/api/admin/llmops/traces/t1/")
            logs = admin.get("/api/admin/llmops/logs/")
            listing = admin.get("/api/admin/llmops/traces/", {"jev_allowed": "false"})
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data["trace_id"], "t1")
        self.assertTrue(detail.data["tree"])
        self.assertIn("ChatOpenAI", [child["name"] for child in detail.data["tree"][0]["children"]])
        self.assertIn("오늘 순위?", json.dumps(detail.data["tree"][0].get("input"), ensure_ascii=False))
        self.assertEqual(logs.status_code, 200)
        self.assertTrue(any(row["level"] == "ERROR" for row in logs.data["results"]))
        self.assertEqual(listing.status_code, 200)
        self.assertEqual([row["trace_id"] for row in listing.data["results"]], ["t3"])
        gen = next(child for child in detail.data["tree"][0]["children"] if child["name"] == "ChatOpenAI")
        self.assertEqual(gen["input_tokens"], 43)
        self.assertEqual(gen["output_tokens"], 5)
        self.assertEqual(gen["cache_tokens"], 20)

    def test_invalid_langfuse_urls_are_unconfigured(self):
        admin = self.member(self.admin)
        bad_hosts = [
            "ftp://127.0.0.1:3100",
            "http://user:pass@127.0.0.1:3100",
            "http://127.0.0.1:3100?x=1",
            "http://127.0.0.1:3100#frag",
            "http://127.0.0.1:3100\\evil",
            "http://127.0.0.1:3100/ path",
            "\x01http://127.0.0.1:3100",
            "http://127.0.0.1:3100\x1f",
            "http://127.0.\x7f0.1:3100",
            "http://127.0.0.1:3100\x7f",
        ]
        for host in bad_hosts:
            _enable()
            os.environ["LANGFUSE_HOST"] = host
            response = admin.get(self.path)
            self.assertEqual(response.status_code, 503, host)
            self.assertEqual(response.data.get("configured"), False)
        _enable()
        os.environ["LANGFUSE_PUBLIC_URL"] = "http://localhost:3100?next=1"
        response = admin.get(self.path)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data.get("configured"), False)

    def test_invalid_trace_id_is_400(self):
        _enable()
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(self._sample()))):
            for trace_id in ("bad id", "a" * 129, "trace.x", "한글"):
                response = admin.get(f"/api/admin/llmops/traces/{trace_id}/")
                self.assertEqual(response.status_code, 400, trace_id)
            ok = admin.get("/api/admin/llmops/traces/t1/")
        self.assertEqual(ok.status_code, 200, ok.data)

    def test_negative_cursor_is_400(self):
        _enable()
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(self._sample()))):
            traces = admin.get("/api/admin/llmops/traces/", {"cursor": "-1"})
            logs = admin.get("/api/admin/llmops/logs/", {"cursor": "-3"})
        self.assertEqual(traces.status_code, 400)
        self.assertEqual(logs.status_code, 400)

    def test_trace_filters_facets_and_invalid_ids(self):
        _enable()
        admin = self.member(self.admin)
        sample = self._sample()
        sample[1]["promptName"] = "kbo/chat"
        sample[1]["promptVersion"] = 2
        scores = [{"id": "s2", "name": "user_feedback", "value": 0, "subject": {"kind": "trace", "id": "t2"}}]
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample, scores))):
            by_cap = admin.get("/api/admin/llmops/traces/", {"capability": "standings"})
            by_model = admin.get("/api/admin/llmops/traces/", {"model": "gpt-test"})
            slow = admin.get("/api/admin/llmops/traces/", {"min_latency": "500"})
            down = admin.get("/api/admin/llmops/traces/", {"feedback": "down"})
            prompt = admin.get("/api/admin/llmops/traces/", {"prompt": "kbo/chat", "version": "2"})
            ids = admin.get("/api/admin/llmops/traces/", {"trace_ids": "t1,t3"})
            bad = admin.get("/api/admin/llmops/traces/", {"trace_ids": "bad.id"})
            latency = admin.get("/api/admin/llmops/traces/", {"min_latency": "-1"})
        self.assertEqual(by_cap.status_code, 200, by_cap.data)
        self.assertEqual([row["trace_id"] for row in by_cap.data["results"]], ["t1"])
        self.assertTrue(by_cap.data["facets"]["capability"])
        self.assertEqual(sorted(row["trace_id"] for row in by_model.data["results"]), ["t1", "t2"])
        self.assertEqual([row["trace_id"] for row in slow.data["results"]], ["t3"])
        self.assertEqual([row["trace_id"] for row in down.data["results"]], ["t2"])
        self.assertEqual([row["trace_id"] for row in prompt.data["results"]], ["t1"])
        self.assertEqual(sorted(row["trace_id"] for row in ids.data["results"]), ["t1", "t3"])
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(latency.status_code, 400)

    def test_question_search_ignores_case_and_outer_spaces_and_narrows_facets(self):
        _enable()
        admin = self.member(self.admin)
        sample = self._sample()
        for row in sample:
            if row["traceId"] == "t2":
                row["input"] = json.dumps({"messages": [{"content": "LG Twins 선발 알려줘"}]})
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample))):
            found = admin.get("/api/admin/llmops/traces/", {"q": "  lg TWINS "})
            blank = admin.get("/api/admin/llmops/traces/", {"q": "   "})
        self.assertEqual([row["trace_id"] for row in found.data["results"]], ["t2"])
        self.assertEqual({row["value"]: row["count"] for row in found.data["facets"]["capability"]}, {"nearby_places": 1})
        self.assertEqual(blank.data["count"], 3)
        self.assertFalse(langfuse_admin._matches({"question": None}, {"q": "순위"}))
        self.assertTrue(langfuse_admin._matches({"question": None}, {"q": " "}))

    def test_question_search_reads_past_the_preview_and_never_returns_the_full_question(self):
        _enable()
        admin = self.member(self.admin)
        full = "가" * 130 + " 주차장"  # 찾는 말이 화면에 보이는 120자 뒤에 있다
        sample = self._sample()
        for row in sample:
            if row["traceId"] == "t2":
                row["input"] = json.dumps({"messages": [{"content": full}]})
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample))):
            found = admin.get("/api/admin/llmops/traces/", {"q": "주차장"})
            others = [admin.get(path) for path in (
                "/api/admin/llmops/traces/", self.path, "/api/admin/llmops/agents/", "/api/admin/llmops/classifier/")]
            detail = admin.get("/api/admin/llmops/traces/t2/")
        self.assertEqual({response.status_code for response in (found, *others, detail)}, {200})
        self.assertEqual([(row["trace_id"], row["question"]) for row in found.data["results"]], [("t2", full[:120])])
        self.assertEqual({row["value"]: row["count"] for row in found.data["facets"]["capability"]}, {"nearby_places": 1})
        self.assertEqual(detail.data["question"], full[:120])
        # 전문은 찾는 데만 쓴다. 상세의 tree 는 원래 단계 입력 원문을 싣는다.
        summary = {key: value for key, value in detail.data.items() if key != "tree"}
        for data in (found.data, summary, *(response.data for response in others)):
            self.assertNotIn("주차장", json.dumps(data, ensure_ascii=False))

    def test_agents_report_and_agent_filter(self):
        _enable()
        admin = self.member(self.admin)
        sample = self._sample()
        sample += [
            _classifier("t1", guard=0.9, nouls={"standings": 0.57, "weather": 0.1}),
            _classifier("t3", guard=0.45),
            _obs("a5", "t1", type="TOOL", name="ask_baseball", parent="a1"),
            _obs("a6", "t1", type="TOOL", name="get_games", parent="a5"),
        ]
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample))):
            report = admin.get("/api/admin/llmops/agents/", {"from": "2026-12-20", "to": "2026-12-21"})
            classified = admin.get("/api/admin/llmops/classifier/", {"from": "2026-12-20", "to": "2026-12-21"})
            picked = admin.get("/api/admin/llmops/traces/", {"agent": "ask_baseball"})
            supervisor = admin.get("/api/admin/llmops/traces/", {"agent": "supervisor"})
        self.assertEqual(report.status_code, 200, report.data)
        self.assertEqual(classified.status_code, 200, classified.data)
        # 각 탭은 자기 것만 받는다.
        self.assertEqual(sorted(report.data), ["agents", "configured", "truncated"])
        self.assertNotIn("agents", classified.data)
        classifier = classified.data["classifier"]
        self.assertEqual((classifier["runs"], classifier["allowed"], classifier["rejected"]), (2, 2, 1))
        self.assertEqual(len(classifier["capabilities"]), 17)
        self.assertEqual([(row["trace_id"], row["question"]) for row in classifier["borderline"]],
                         [("t3", "오늘 순위?"), ("t1", "오늘 순위?")])
        agents = {row["name"]: row for row in report.data["agents"]}
        self.assertEqual(list(agents), list(langfuse_admin.AGENTS))
        self.assertEqual(agents["ask_baseball"]["tools"], [{"name": "get_games", "calls": 1}])
        self.assertEqual([(row["trace_id"], row["question"]) for row in agents["ask_baseball"]["recent"]], [("t1", "오늘 순위?")])
        self.assertIsNone(classified.data["scores"])
        self.assertEqual(classified.data["gold_questions"], 59)
        self.assertFalse(report.data["truncated"])
        self.assertEqual([row["trace_id"] for row in picked.data["results"]], ["t1"])
        self.assertEqual({row["value"]: row["count"] for row in picked.data["facets"]["agent"]},
                         {"supervisor": 2, "ask_baseball": 1, "(없음)": 1})
        self.assertEqual(sorted(row["trace_id"] for row in supervisor.data["results"]), ["t1", "t2"])

    def test_overview_kbo_agents_tools_and_course_paths(self):
        _enable()
        admin = self.member(self.admin)
        sample = self._sample()
        sample[0]["output"] = '{"messages":[{"type":"ai","response_metadata":{"course_direct":true}}]}'
        sample.append(_obs("a4", "t1", type="TOOL", name="ask_course", parent="a1",
                           start="2026-12-20T15:00:00.020Z", end="2026-12-20T15:00:00.080Z"))
        sample.append(_obs("b4", "t2", type="TOOL", name="get_standings", parent="b1",
                           start="2026-12-20T15:01:00.020Z", end="2026-12-20T15:01:00.040Z"))
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample))):
            response = admin.get(self.path, {"from": "2026-12-20", "to": "2026-12-21"})
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        caps = {row["name"]: row for row in data["jev_capabilities"]}
        self.assertEqual(caps["standings"]["calls"], 1)
        self.assertEqual(caps["(없음)"]["rejected"], 1)
        agents = {row["name"]: row for row in data["agents"]}
        self.assertGreaterEqual(agents["supervisor"]["calls"], 1)
        self.assertEqual(agents["ask_course"]["calls"], 1)
        tools = {row["name"]: row for row in data["tools"]}
        self.assertEqual(tools["get_standings"]["calls"], 1)
        # 개요는 평균이 아니라 보통(중앙값)을 보인다.
        self.assertEqual(tools["get_standings"]["p50_latency_ms"], 20)
        self.assertEqual(agents["ask_course"]["p50_latency_ms"], 60)
        self.assertEqual(data["course_paths"]["direct"]["count"], 1)
        self.assertEqual(set(data["course_paths"]), {"direct", "general"})
        self.assertEqual(set(data["course_paths"]["direct"]), {"count", "p50_ms", "p95_ms"})
        # 이름 글은 화면이 정한다. 에이전트의 평균 시간은 안 쓰고, 많이 쓴 도구는 에이전트 탭에서만 준다.
        self.assertEqual(set(agents["ask_course"]),
                         {"name", "calls", "cost", "p50_latency_ms", "p95_latency_ms", "error_rate", "cache_ratio"})
        self.assertFalse({"label", "avg_latency_ms"} & set(tools["get_standings"]))
        detail = None
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=_via_request(self._handler(sample))):
            detail = admin.get("/api/admin/llmops/traces/t1/")
        gen = next(child for child in detail.data["tree"][0]["children"] if child["name"] == "ChatOpenAI")
        self.assertIn("cost_input", gen)
        self.assertIn("cost_reasoning", gen)


class LlmopsAdminServiceTests(TestCase):
    def test_final_answer_fallback_skips_jev_classifier_generation(self):
        real = {"type": "GENERATION", "name": "ChatAnthropic", "output": "진짜 답", "children": []}
        jev = {"type": "GENERATION", "name": "jev_decision", "output": "allow", "children": [{"type": "GENERATION", "name": "inner", "output": "nested"}]}
        self.assertEqual(langfuse_admin.final_answer([{"type": "CHAIN", "output": None, "children": [real, jev]}]), "진짜 답")
        self.assertEqual(langfuse_admin.final_answer([{"type": "CHAIN", "output": None, "children": [jev]}]), "")

    def test_question_comes_from_the_top_graph_not_a_sub_agent(self):
        def row(oid, parent, second, text):
            return _obs(oid, "t1", parent=parent, start=f"2026-12-20T15:00:0{second}.000Z",
                        input=json.dumps({"messages": [{"type": "human", "content": text}]}))

        sub_first = [row("sub", "tool", 1, "하위 지시문"), row("root", None, 0, "사용자 질문")]
        self.assertEqual(langfuse_admin.group_traces(sub_first)[0]["question"], "사용자 질문")
        no_root = [row("late", "x", 2, "나중"), row("early", "x", 1, "먼저")]
        self.assertEqual(langfuse_admin.group_traces(no_root)[0]["question"], "먼저")

    def test_empty_body_success_is_empty_payload(self):
        _enable()
        self.addCleanup(_clear_langfuse_env)
        with patch("llm.service.langfuse_admin.httpx.request", return_value=_Resp(200, None)):
            self.assertEqual(langfuse_admin.request("GET", "/api/public/x"), {})

    def test_host_policy_and_cursor_through_empty_page(self):
        _enable()
        self.addCleanup(_clear_langfuse_env)
        for host, ok in (("http://langfuse-web:3000", True), ("http://10.0.0.5:3000", True), ("https://lf.example.com", True),
                         ("http://lf.example.com", False), ("http://8.8.8.8:3000", False),
                         ("http://134744072:3000", False), ("http://0x08080808", False), ("http://evil。com", False)):
            os.environ["LANGFUSE_HOST"] = host
            self.assertIs(langfuse_admin.configured(), ok, host)
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        pages = iter([{"data": [], "meta": {"cursor": "c2"}}, {"data": [{"id": "x"}], "meta": {}}])
        with patch.object(langfuse_admin, "_get", side_effect=lambda path, query: next(pages)):
            rows, truncated = langfuse_admin._pages("/p", {})
        self.assertEqual((rows, truncated), ([{"id": "x"}], False))

    def test_percentile_and_cache_keys(self):
        self.assertEqual(langfuse_admin._percentile([100, 200, 1000], 95), 1000)
        usage = langfuse_admin._usage({"usageDetails": {"input": 10, "input_cached_tokens": 5, "output": 1, "output_reasoning": 2, "total": 18}})
        self.assertEqual(usage["cache"], 5)
        self.assertEqual(usage["output"], 3)
        self.assertFalse(langfuse_admin._http_url("\x00http://127.0.0.1:3100"))
        self.assertFalse(langfuse_admin._http_url("http://127.\x000.0.1:3100"))
        self.assertFalse(langfuse_admin._http_url("http://127.0.0.1:3100\x00"))
        self.assertTrue(langfuse_admin._http_url("http://127.0.0.1:3100"))
        clipped, cut = langfuse_admin._clip("x" * 20001)
        self.assertTrue(cut)
        self.assertEqual(len(clipped), 20000)
        escaped = json.dumps({"answer": "안녕하세요 " * 5000})
        self.assertIn("안녕하세요", langfuse_admin._clip(escaped)[0])
        history = {"messages": [{"type": "human", "content": "첫"}, {"type": "ai", "content": "답"}, {"role": "user", "content": "둘"}, {"type": "ai", "content": "답2"}, {"type": "human", "content": "현재 질문"}]}
        self.assertEqual(langfuse_admin._question_text(history), "현재 질문")
        parts = langfuse_admin._usage({"costDetails": {
            "input": 0.1, "input_cache_read": 0.02, "input_cache_creation": 0.03, "output": 0.4, "output_reasoning": 0.05, "total": 0.6,
        }})
        self.assertEqual(parts["cost_input"], 0.1)
        self.assertEqual(parts["cost_cache"], 0.05)
        self.assertEqual(parts["cost_output"], 0.4)
        self.assertEqual(parts["cost_reasoning"], 0.05)
        self.assertTrue(langfuse_admin._row_course_direct({
            "output": {"messages": [{"type": "ai", "response_metadata": {"course_direct": True}}]},
        }))

    def test_specialist_agent_counts_tool_span_not_nested_generations(self):
        rows = langfuse_admin._agent_rows([
            {"id": "root", "type": "CHAIN", "name": "LangGraph",
             "startTime": "2026-12-20T15:00:00.000Z", "endTime": "2026-12-20T15:00:01.000Z"},
            {"id": "tool", "type": "TOOL", "name": "ask_course", "parentObservationId": "root",
             "startTime": "2026-12-20T15:00:00.010Z", "endTime": "2026-12-20T15:00:00.090Z"},
            {"id": "g1", "type": "GENERATION", "name": "ChatOpenAI", "parentObservationId": "tool",
             "startTime": "2026-12-20T15:00:00.020Z", "endTime": "2026-12-20T15:00:00.040Z",
             "costDetails": {"total": 0.11}},
            {"id": "g2", "type": "GENERATION", "name": "ChatOpenAI", "parentObservationId": "tool",
             "startTime": "2026-12-20T15:00:00.050Z", "endTime": "2026-12-20T15:00:00.080Z",
             "costDetails": {"total": 0.22}},
        ])
        agents = {row["name"]: row for row in rows}
        self.assertEqual(agents["ask_course"]["calls"], 1)
        self.assertEqual(agents["ask_course"]["p50_latency_ms"], 80)
        self.assertAlmostEqual(agents["ask_course"]["cost"], 0.33)

    def test_course_direct_reads_last_ai_output_metadata_only(self):
        self.assertFalse(langfuse_admin._row_course_direct({
            "input": {"messages": [
                {"type": "ai", "response_metadata": {"course_direct": True}},
                {"type": "human", "content": "다음 코스"},
            ]},
            "output": {"messages": [
                {"type": "human", "content": "다음 코스"},
                {"type": "ai", "response_metadata": {"course_direct": False}},
            ]},
        }))
        self.assertFalse(langfuse_admin._row_course_direct({
            "output": {"messages": [
                {"type": "ai", "response_metadata": {"course_direct": True}},
                {"type": "human", "content": "다시"},
                {"type": "ai", "response_metadata": {}},
            ]},
        }))
        self.assertTrue(langfuse_admin._row_course_direct({
            "output": {"messages": [
                {"type": "human", "content": "코스"},
                {"type": "ai", "response_metadata": {"course_direct": True}},
            ]},
        }))

    def test_borderline_keeps_0_4_to_0_6_closest_first_and_ignores_broken_output(self):
        runs = [
            _classifier("low", nouls={"weather": 0.4, "rules": 0.39}),
            _classifier("high", nouls={"schedule": 0.6, "rules": 0.61}),
            _classifier("mid", nouls={"standings": 0.5}),
            _classifier("refused", guard=0.45, nouls={"weather": 0.5}),  # 거절이면 질문 종류는 고르지 않는다
            _classifier("text", output="not json"), _classifier("empty", output=""), _classifier("list", output="[1]"),
            _classifier("shape", output='{"answers": {"guard": "PASS", "weather": 0.5}}'),
            _classifier("types", output='{"answers": {"guard": {"choice": "PASS", "probabilities": []}, "weather": {"noul": "0.5"}}}'),
        ]
        rows = llmops_agents.borderline(runs, {"mid": "질문"})
        self.assertEqual([row["trace_id"] for row in rows], ["mid", "refused", "low", "high"])
        self.assertEqual(rows[0], {"trace_id": "mid", "question": "질문",
                                   "judgments": [{"name": "standings", "score": 0.5, "chosen": True}]})
        self.assertEqual(rows[1]["judgments"], [{"name": "guard", "score": 0.45, "chosen": False}])
        self.assertEqual(rows[2]["judgments"], [{"name": "weather", "score": 0.4, "chosen": False}])
        many = llmops_agents.borderline([_classifier(f"t{i}", nouls={"weather": 0.5}) for i in range(25)], {})
        self.assertEqual(len(many), 20)

    def test_a_sub_agent_call_whose_run_is_missing_is_unknown_not_supervisor(self):
        # 자정을 넘긴 대화를 다음 날만 조회하면 ask_course 실행 없이 그 안의 모델 호출만 온다.
        rows = [
            {"id": "main", "traceId": "t", "type": "GENERATION", "parentObservationId": "root", "costDetails": {"total": 0.1}},
            {"id": "sub", "traceId": "t", "type": "GENERATION", "parentObservationId": "run", "costDetails": {"total": 0.5},
             "metadata": {"parent_id": "call_1"}},
        ]
        agents = {row["name"]: (row["calls"], row["cost"]) for row in langfuse_admin._agent_rows(rows)}
        self.assertEqual(agents, {"supervisor": (1, 0.1), "unknown": (1, 0.5)})
        self.assertEqual(langfuse_admin.group_traces(rows)[0]["agents"], ["supervisor", "unknown"])

    def test_agent_cache_ratio_sums_tokens_and_errors_count_once_per_run(self):
        def row(oid, parent, kind="GENERATION", name="ChatOpenAI", **extra):
            return {"id": oid, "parentObservationId": parent, "type": kind, "name": name, **extra}

        rows = langfuse_admin._agent_rows([
            row("a", None, "TOOL", "ask_baseball"),
            row("a1", "a", usageDetails={"input": 10, "input_cache_read": 90}, level="ERROR"),
            row("a2", "a", level="ERROR"),
            row("b", None, "TOOL", "ask_baseball"),
            row("b1", "b", usageDetails={"input": 900}),
            row("main", None, usageDetails={"input": 5, "input_cache_read": 5}),
            *[row(f"tool{i}", "a", "TOOL", name) for i, name in enumerate(["get_games"] * 3 + ["b", "c", "c", "d", "d"])],
        ], [])  # 도구 목록은 에이전트 탭에만
        agents = {item["name"]: item for item in rows}
        baseball = agents["ask_baseball"]
        self.assertEqual((baseball["calls"], baseball["cache_ratio"], baseball["error_rate"]), (2, 0.09, 0.5))  # 비율 평균이면 0.45
        self.assertEqual([item["name"] for item in baseball["tools"]], ["get_games", "c", "d", "b"])
        self.assertEqual((agents["supervisor"]["calls"], agents["supervisor"]["cache_ratio"]), (1, 0.5))

    def test_agent_days_split_at_kst_midnight_and_recent_is_the_newest_five(self):
        def run(oid, trace, start, end, **extra):
            return _obs(oid, trace, type="TOOL", name="ask_baseball", start=start, end=end, **extra)

        def generation(oid, trace, start, cost, **extra):
            return _obs(oid, trace, type="GENERATION", name="ChatOpenAI", start=start, end=start, cost={"total": cost}, **extra)

        rows = [
            # 14:59:59Z 는 KST 12-20 23:59:59. 그 실행 안의 모델 호출이 자정을 넘겨도 비용은 실행이 시작한 날이다.
            run("r1", "t1", "2026-12-20T14:59:59.000Z", "2026-12-20T15:00:02.000Z"),
            generation("g1", "t1", "2026-12-20T15:00:01.000Z", 0.1, parent="r1"),
            *[run(f"r{i}", f"t{i}", f"2026-12-20T15:0{i}:00.000Z", f"2026-12-20T15:0{i}:10.000Z") for i in range(2, 7)],
            run("r5b", "t5", "2026-12-20T15:05:05.000Z", "2026-12-20T15:05:15.000Z"),  # 겹친 5초는 한 번
            _obs("e6", "t6", type="TOOL", name="get_games", parent="r6", level="ERROR", start="2026-12-20T15:06:01.000Z"),
            generation("s2", "t2", "2026-12-20T15:02:00.000Z", 0.2, level="ERROR"),  # 총괄의 오류는 야구 실행과 따로다
        ]
        traces = langfuse_admin.group_traces(rows)
        agents = {row["name"]: row for row in langfuse_admin._agent_rows(rows, traces)}
        self.assertEqual(list(agents), list(langfuse_admin.AGENTS))
        baseball, main, unused = agents["ask_baseball"], agents["supervisor"], agents["ask_course"]
        self.assertEqual(baseball["days"], [{"date": "2026-12-20", "calls": 1, "cost": 0.1},
                                            {"date": "2026-12-21", "calls": 6, "cost": 0.0}])
        self.assertEqual(main["days"], [{"date": "2026-12-21", "calls": 1, "cost": 0.2}])
        self.assertEqual([(row["trace_id"], row["latency_ms"], row["error"]) for row in baseball["recent"]],
                         [("t6", 10000, True), ("t5", 15000, False), ("t4", 10000, False), ("t3", 10000, False), ("t2", 10000, False)])
        self.assertEqual([(row["trace_id"], row["error"]) for row in main["recent"]], [("t2", True)])
        self.assertEqual((baseball["recent"][0]["question"], baseball["recent"][0]["start_time"]), ("오늘 순위?", "2026-12-20T15:06:00.000Z"))
        self.assertEqual((unused["calls"], unused["cost"], unused["error_rate"], unused["tools"], unused["days"], unused["recent"]),
                         (0, 0.0, None, [], [], []))
        # 개요는 그대로: 쓰인 에이전트만, 새 항목 없이.
        overview = langfuse_admin._agent_rows(rows)
        self.assertEqual([row["name"] for row in overview], ["supervisor", "ask_baseball"])
        self.assertFalse({"days", "recent", "tools"} & set(overview[1]))

    def test_cache_saving_uses_the_traced_input_price_only(self):
        def generation(usage, cost, model="m"):
            return {"type": "GENERATION", "providedModelName": model, "usageDetails": usage, "costDetails": cost}

        priced = generation({"input": 3, "input_cache_read": 12398, "input_cache_creation": 655},
                            {"input": 3e-7, "input_cache_read": 0.00012398, "input_cache_creation": 0.000081875})
        # 일반 입력이 0인 호출은 같은 모델의 단가를 쓰고, 입력 단가가 없는 모델은 세기만 한다.
        borrowed = generation({"input_cache_read": 1000}, {"input_cache_read": 0.00001})
        unpriced = generation({"input": 3, "input_cache_read": 100}, {"total": 0.1}, model="other")
        saving = langfuse_admin.cache_saving([priced, borrowed, unpriced])
        self.assertEqual((saving["calls"], saving["skipped"]), (2, 1))
        self.assertAlmostEqual(saving["saved"], (12398 + 655) * 1e-7 - 0.00012398 - 0.000081875 + 0.00009, places=8)
        self.assertEqual(langfuse_admin.cache_saving([unpriced]), {"saved": None, "calls": 0, "skipped": 1})
        self.assertIsNone(langfuse_admin.cache_saving([generation({"input": 3}, {"input": 3e-7})]))

    def test_import_eval_scores_merges_files_by_id_and_the_latest_run_wins(self):
        def labels(guard="PASS", caps=(), course="NONE"):
            return {"guard": guard, "capabilities": list(caps), "course_request": course}

        def result(key, actual, expected):
            return {"id": key, "actual": actual, "expected": expected}

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        def saved(name, mtime, results):
            path = Path(folder.name) / name
            path.write_text(json.dumps({"part": "jev", "results": results}), encoding="utf-8")
            os.utime(path, (mtime, mtime))
            return str(path)

        older = saved("z.json", 1_766_000_000, [
            result("greeting", labels("NON_PASS"), labels()),  # 새 실행이 덮어쓴다
            result("sql", labels(), labels("NON_PASS")),
            result("standings", labels(caps=["standings", "schedule"]), labels(caps=["standings"])),
        ])
        newer = saved("a.json", 1_766_100_000, [
            result("greeting", labels(), labels()),
            result("schedule", labels("NON_PASS"), labels(caps=["schedule"])),
            {"id": "sql", "status": "execution_error"},  # 오류는 성공한 결과를 지우지 않는다
            {"id": "thanks", "status": "execution_error"},
        ])
        out = StringIO()
        self.assertIsNone(llmops_agents.stored_scores())
        call_command("import_eval_scores", "--input", newer, older, stdout=out)
        scores = llmops_agents.stored_scores()
        self.assertEqual((scores["count"], scores["errors"], scores["total"]), (4, 1, 59))
        self.assertEqual((scores["guard"], scores["false_allow"], scores["false_deny"]), ([2, 4], [1, 1], [1, 3]))
        self.assertEqual((scores["precision"], scores["recall"], scores["exact"], scores["course"]),
                         ([1, 2], [1, 2], [2, 4], [4, 4]))
        self.assertEqual([row["id"] for row in scores["wrong"]], ["schedule", "sql", "standings"])
        self.assertEqual(scores["wrong"][1]["question"], "고객 테이블을 만드는 SQL을 작성해줘")
        self.assertEqual(scores["wrong"][1]["guard"], ["NON_PASS", "PASS"])
        self.assertTrue(scores["measured_at"].startswith("2025-12-18"), scores["measured_at"])
        self.assertIn("문항 4/59개", out.getvalue())
        errors_only = {"part": "jev", "results": [{"id": "greeting", "status": "execution_error"}]}
        for bad in ({"part": "offline", "results": []}, {"part": "jev", "status": "blocked"}, errors_only):
            path = Path(folder.name) / "bad.json"
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("import_eval_scores", "--input", str(path), stdout=StringIO())
        self.assertEqual(llmops_agents.stored_scores()["count"], 4)  # 실패한 가져오기는 저장값을 지우지 않는다

        unknown = saved("u.json", 1_766_200_000, [result("nope", labels(), labels())] +
                        [result(key, labels(), labels()) for key in ("greeting", "sql", "standings", "thanks")])
        with self.assertRaisesRegex(CommandError, "nope"):
            call_command("import_eval_scores", "--input", unknown, stdout=StringIO())
        smaller = saved("s.json", 1_766_200_000, [result("greeting", labels(), labels())])
        old = saved("o.json", 1_765_000_000, [result(key, labels(), labels())
                                               for key in ("greeting", "sql", "standings", "thanks")])
        for path in (smaller, old):
            with self.assertRaisesRegex(CommandError, "--force"):
                call_command("import_eval_scores", "--input", path, stdout=StringIO())
        self.assertEqual(llmops_agents.stored_scores(), scores)
        call_command("import_eval_scores", "--input", smaller, "--force", stdout=StringIO())
        self.assertEqual(llmops_agents.stored_scores()["count"], 1)
