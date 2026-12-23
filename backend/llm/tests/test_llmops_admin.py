"""Admin LLMOps Langfuse proxy: auth, 503, aggregation, HTTP errors, secret redaction."""
import json
import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.service import langfuse_admin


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
        for client in (APIClient(), self.member(self.staff)):
            self.assertIn(client.get(self.path).status_code, (401, 403))
        admin = self.member(self.admin)
        response = admin.get(self.path)
        self.assertEqual(response.status_code, 503)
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
        self.assertEqual(data["course_paths"]["direct"]["count"], 1)
        self.assertEqual(data["course_paths"]["direct_key"], "response_metadata.course_direct")
        self.assertEqual(data["course_paths"]["request_key"], "course_request")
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
        self.assertEqual(langfuse_admin._preview(history), "현재 질문")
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
        self.assertEqual(agents["ask_course"]["avg_latency_ms"], 80)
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
