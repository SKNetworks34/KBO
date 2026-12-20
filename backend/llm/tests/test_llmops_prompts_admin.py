"""Admin prompt catalog, labels, versions, and gated playground. Langfuse and models are mocked."""
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from llm.models import LlmopsDailySpend
from llm.service import llmops_budget


def _clear_env():
    for key in (
        "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_PUBLIC_URL",
        "LLMOPS_PLAYGROUND_ENABLED", "LLMOPS_PLAYGROUND_DAILY_USD", "LLM_MODEL",
    ):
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


PROMPTS = {
    1: {"name": "kbo/main", "version": 1, "prompt": "hello\nold", "labels": ["production"], "type": "text",
        "commitMessage": "first", "createdAt": "2026-12-01T00:00:00.000Z"},
    2: {"name": "kbo/main", "version": 2, "prompt": "hello\nnew", "labels": ["latest"], "type": "text",
        "commitMessage": "second", "createdAt": "2026-12-02T00:00:00.000Z"},
}


def _handler(fail=None, seen=None):
    seen = seen if seen is not None else []

    def fake(method, url, params=None, json=None, auth=None, timeout=None):
        params = params or {}
        seen.append((method, url, params, json))
        if fail:
            return _Resp(fail, {"message": "nope"})
        if url.endswith("/api/public/v2/prompts") and method == "GET":
            return _Resp(200, {"data": [
                {"name": "kbo/main", "versions": [1, 2], "labels": ["production", "latest"],
                 "lastUpdatedAt": "2026-12-02T00:00:00.000Z"},
                {"name": "other/skip", "versions": [1], "labels": [], "lastUpdatedAt": ""},
            ], "meta": {"page": 1, "totalPages": 1}})
        if url.endswith("/api/public/v2/prompts") and method == "POST":
            return _Resp(200, {"name": json["name"], "version": 3, "prompt": json["prompt"], "labels": json.get("labels") or []})
        if "/versions/" in url and method == "PATCH":
            return _Resp(200, {"name": "kbo/main", "version": 2, "labels": json.get("newLabels") or [], "prompt": "hello\nnew"})
        if "/api/public/v2/prompts/" in url and method == "GET":
            if params.get("label") == "production":
                return _Resp(200, PROMPTS[1])
            if params.get("label"):
                return _Resp(404, {"message": "missing"})
            version = int(params.get("version") or 1)
            row = PROMPTS.get(version)
            return _Resp(200, row) if row else _Resp(404, {"message": "missing"})
        if url.endswith("/api/public/v2/observations"):
            return _Resp(200, {"data": [{
                "id": "obs1", "traceId": "t1", "type": "GENERATION", "name": "ChatOpenAI",
                "startTime": "2026-12-20T15:00:00.000Z", "endTime": "2026-12-20T15:00:00.080Z",
                "promptName": "kbo/main", "promptVersion": 1, "model": "gpt-6-luna",
                "usageDetails": {"input": 10, "output": 4, "total": 14}, "costDetails": {"total": 0.01},
                "input": {"messages": [{"role": "system", "content": "hello"}, {"role": "user", "content": "순위?"}]},
                "projectId": "kbo-chat",
            }], "meta": {}})
        if url.endswith("/api/public/v3/scores"):
            return _Resp(200, {"data": [{
                "id": "s1", "name": "user_feedback", "value": 0, "subject": {"kind": "trace", "id": "t1"},
            }], "meta": {}})
        return _Resp(404, {"message": url})

    def fake_get(url, params=None, auth=None, timeout=None):
        return fake("GET", url, params=params, auth=auth, timeout=timeout)

    fake.get = fake_get
    return fake


@override_settings(ROOT_URLCONF="config.urls")
class LlmopsPromptsAdminTests(TestCase):
    def setUp(self):
        _clear_env()
        LlmopsDailySpend.objects.all().delete()
        self.addCleanup(_clear_env)
        self.addCleanup(lambda: LlmopsDailySpend.objects.all().delete())
        User = get_user_model()
        self.staff = User.objects.create_user(username="prompt-staff", password="x", is_staff=True)
        self.admin = User.objects.create_user(username="prompt-admin", password="x", is_superuser=True)

    def member(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def test_auth_and_unconfigured(self):
        path = "/api/admin/llmops/prompts/catalog/"
        for client in (APIClient(), self.member(self.staff)):
            self.assertIn(client.get(path).status_code, (401, 403))
        response = self.member(self.admin).get(path)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data.get("configured"), False)

    def test_catalog_detail_diff_and_hides_secret(self):
        _enable()
        handler = _handler()
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            listing = admin.get("/api/admin/llmops/prompts/catalog/", {"from": "2026-12-20", "to": "2026-12-21"})
            detail = admin.get("/api/admin/llmops/prompts/item/", {"name": "kbo/main", "left": "1", "right": "2"})
        self.assertEqual(listing.status_code, 200, listing.data)
        names = [row["name"] for row in listing.data["results"]]
        self.assertEqual(names, ["kbo/main"])
        version = next(row for row in listing.data["results"][0]["versions"] if row["version"] == 1)
        self.assertEqual(version["calls"], 1)
        self.assertEqual(version["thumbs_down"], 1)
        self.assertEqual(version["labels"], ["production"])
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data["production_version"], 1)
        self.assertEqual(detail.data["versions"][0]["prompt"], "hello\nnew")
        dumped = json.dumps(listing.data) + json.dumps(detail.data)
        self.assertNotIn("sk-secret-test", dumped)

    def test_catalog_fetches_production_and_staging_labels_only(self):
        _enable()
        seen = []
        handler = _handler(seen=seen)
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            listing = self.member(self.admin).get("/api/admin/llmops/prompts/catalog/")
        self.assertEqual(listing.status_code, 200, listing.data)
        prompt_gets = [row for row in seen if row[0] == "GET" and "/api/public/v2/prompts/" in row[1]]
        self.assertEqual(sorted(row[2].get("label") for row in prompt_gets), ["production", "staging"])
        self.assertFalse(any("version" in (row[2] or {}) for row in prompt_gets))

    def test_http_error_is_not_zeroed(self):
        _enable()
        handler = _handler(fail=500)
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            response = self.member(self.admin).get("/api/admin/llmops/prompts/catalog/")
        self.assertEqual(response.status_code, 502)
        self.assertNotEqual(response.data.get("results"), [])
        self.assertIn("Langfuse HTTP 500", response.data.get("detail", ""))

    def test_label_patch_sends_only_requested_labels(self):
        _enable()
        seen = []
        handler = _handler(seen=seen)
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            response = self.member(self.admin).post(
                "/api/admin/llmops/prompts/item/labels/",
                {"name": "kbo/main", "version": 1, "labels": ["production"]},
                format="json",
            )
        self.assertEqual(response.status_code, 200, response.data)
        patch_calls = [row for row in seen if row[0] == "PATCH"]
        self.assertEqual(len(patch_calls), 1)
        self.assertEqual(patch_calls[0][3], {"newLabels": ["production"]})
        self.assertNotIn("latest", json.dumps(patch_calls[0][3]))

    def test_preview_warns_and_create_version_has_no_labels(self):
        _enable()
        seen = []
        handler = _handler(seen=seen)
        admin = self.member(self.admin)
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            preview = admin.get("/api/admin/llmops/prompts/item/preview/", {
                "name": "kbo/main", "version": "2", "label": "production",
            })
            created = admin.post("/api/admin/llmops/prompts/item/versions/", {
                "name": "kbo/main", "prompt": "hello\nnewer", "commit_message": "edit",
            }, format="json")
            labeled = admin.post("/api/admin/llmops/prompts/item/versions/", {
                "name": "kbo/main", "prompt": "x", "commit_message": "nope", "labels": ["production"],
            }, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertIn("EVALUATION_CRITERIA.md", preview.data["warning"])
        self.assertEqual(preview.data["current_version"], 1)
        self.assertEqual(preview.data["current_prompt"], "hello\nold")
        self.assertEqual(preview.data["target_prompt"], "hello\nnew")
        self.assertEqual(created.status_code, 200, created.data)
        post = next(row for row in seen if row[0] == "POST")
        self.assertEqual(post[3]["labels"], [])
        self.assertEqual(labeled.status_code, 400)

    def test_playground_off_cap_mock_and_replay(self):
        _enable()
        admin = self.member(self.admin)
        handler = _handler()
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            off = admin.post("/api/admin/llmops/prompts/playground/run/", {
                "name": "kbo/main", "version": 1, "model": "gpt-6-luna", "input": "hi",
            }, format="json")
        self.assertEqual(off.status_code, 403)
        os.environ["LLMOPS_PLAYGROUND_ENABLED"] = "true"
        os.environ["LLMOPS_PLAYGROUND_DAILY_USD"] = "1"
        fake = {"output": "ok", "input_tokens": 3, "output_tokens": 2, "latency_ms": 12, "cost": 0.001}
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler), \
             patch("llm.service.llmops_prompts._invoke", return_value=fake) as invoke:
            run = admin.post("/api/admin/llmops/prompts/playground/run/", {
                "name": "kbo/main", "version": 1, "compare_version": 2, "model": "gpt-6-luna",
                "variables": {}, "input": "hi",
            }, format="json")
            replay = admin.get("/api/admin/llmops/prompts/replay/", {"trace": "t1", "obs": "obs1"})
            ran = admin.post("/api/admin/llmops/prompts/playground/run/", {
                "trace": "t1", "obs": "obs1", "model": "gpt-6-luna",
            }, format="json")
            bad_model = admin.post("/api/admin/llmops/prompts/playground/run/", {
                "name": "kbo/main", "version": 1, "model": "not-in-app",
            }, format="json")
        self.assertEqual(run.status_code, 200, run.data)
        self.assertEqual(len(run.data["results"]), 2)
        self.assertEqual(invoke.call_count, 3)
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data["messages"][1]["content"], "순위?")
        self.assertEqual(ran.status_code, 200, ran.data)
        self.assertTrue(ran.data["replay"])
        self.assertEqual(bad_model.status_code, 400)
        LlmopsDailySpend.objects.update_or_create(
            day=datetime.now(timezone.utc).date(), scope="playground",
            defaults={"reserved_usd": 0, "spent_usd": Decimal("1")},
        )
        with patch("llm.service.langfuse_admin.httpx.get", side_effect=handler.get), \
             patch("llm.service.langfuse_admin.httpx.request", side_effect=handler):
            capped = admin.post("/api/admin/llmops/prompts/playground/run/", {
                "name": "kbo/main", "version": 1, "model": "gpt-6-luna",
            }, format="json")
        self.assertEqual(capped.status_code, 429)

    def test_budget_second_reserve_over_cap_is_rejected(self):
        first = llmops_budget.reserve("playground", 0.6, 1.0)
        self.assertIsNotNone(first)
        with self.assertRaises(llmops_budget.BudgetExceeded):
            llmops_budget.reserve("playground", 0.6, 1.0)
        row = LlmopsDailySpend.objects.get(scope="playground")
        self.assertEqual(row.reserved_usd, Decimal("0.6"))

    def test_budget_settle_replaces_reservation_with_actual(self):
        token = llmops_budget.reserve("playground", 0.5, 1.0)
        llmops_budget.settle(token, 0.2)
        row = LlmopsDailySpend.objects.get(scope="playground")
        self.assertEqual(row.reserved_usd, Decimal("0"))
        self.assertEqual(row.spent_usd, Decimal("0.2"))
        self.assertEqual(llmops_budget.spent("playground"), 0.2)

    def test_budget_exception_releases_reservation(self):
        token = llmops_budget.reserve("playground", 0.4, 1.0)
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            llmops_budget.settle(token, 0)
        row = LlmopsDailySpend.objects.get(scope="playground")
        self.assertEqual(row.reserved_usd, Decimal("0"))
        self.assertEqual(row.spent_usd, Decimal("0"))

    def test_failed_label_write_is_audited(self):
        _enable()
        handler = _handler(fail=500)
        with patch("llm.service.langfuse_admin.httpx.request", side_effect=handler), \
             self.assertLogs("llm.service.llmops_prompts", level="INFO") as captured:
            response = self.member(self.admin).post(
                "/api/admin/llmops/prompts/item/labels/",
                {"name": "kbo/main", "version": 1, "labels": ["production"]},
                format="json",
            )
        self.assertEqual(response.status_code, 502)
        self.assertTrue(any("result=fail" in line and "action=labels" in line for line in captured.output))
