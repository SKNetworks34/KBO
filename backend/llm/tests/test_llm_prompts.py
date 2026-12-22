"""Prompt registry fallback, sync_prompts rules, and search-span no-op. Langfuse is mocked."""
import hashlib
import json
import logging
import os
from datetime import datetime, timedelta
from io import StringIO
from itertools import count
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import SimpleTestCase
from langchain.agents.middleware import ModelRequest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from llm.service import langfuse_tracing, prompts
from llm.v2.agent.common import build_agent
from llm.v2.middleware import jev_guidelines
from llm.v2.middleware.jev_guidelines import JevGuidelineMiddleware
from llm.v2.tests.test_chain import ScriptedModel, call, fake_tools


def _clear_langfuse_env():
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        os.environ.pop(key, None)


class PromptRegistryTests(SimpleTestCase):
    def setUp(self):
        _clear_langfuse_env()
        prompts._fail_until.clear()
        self.addCleanup(_clear_langfuse_env)
        self.addCleanup(prompts._fail_until.clear)

    def test_unconfigured_returns_fallback(self):
        self.assertEqual(prompts.get_prompt("kbo/main", "FALLBACK TEXT"), "FALLBACK TEXT")
        self.assertIsNone(prompts.current_client())

    def test_fetch_error_returns_fallback(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        with patch.object(langfuse_tracing, "client", side_effect=RuntimeError("down")):
            self.assertEqual(prompts.get_prompt("kbo/main", "FALLBACK TEXT"), "FALLBACK TEXT")
        self.assertIsNone(prompts.current_client())

    def test_failed_fetch_is_not_retried_until_ttl(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        lf = MagicMock()
        lf.get_prompt.side_effect = RuntimeError("down")
        clock = {"now": 1000.0}
        with patch.object(langfuse_tracing, "client", return_value=lf), \
                patch("llm.service.prompts.time.monotonic", side_effect=lambda: clock["now"]):
            self.assertEqual(prompts.get_prompt("kbo/main", "FALLBACK TEXT"), "FALLBACK TEXT")
            self.assertEqual(lf.get_prompt.call_count, 1)
            kwargs = lf.get_prompt.call_args.kwargs
            self.assertEqual(kwargs.get("max_retries"), 0)
            self.assertEqual(kwargs.get("fetch_timeout_seconds"), 1)
            self.assertEqual(prompts.get_prompt("kbo/main", "FALLBACK TEXT"), "FALLBACK TEXT")
            self.assertEqual(lf.get_prompt.call_count, 1)
            clock["now"] += prompts.CACHE_TTL_SECONDS + 0.1
            self.assertEqual(prompts.get_prompt("kbo/main", "FALLBACK TEXT"), "FALLBACK TEXT")
            self.assertEqual(lf.get_prompt.call_count, 2)

    def test_template_render_matches_original_strings(self):
        from llm.v2.club.prompts import SYSTEM as CLUB_SYSTEM
        from llm.v2.nearby.prompts import SYSTEM as NEARBY_SYSTEM

        today = "2026-12-21"
        self.assertEqual(
            prompts.get_prompt("kbo/club", CLUB_SYSTEM, today=today),
            CLUB_SYSTEM.format(today=today),
        )
        label = "숙소"
        self.assertEqual(
            prompts.get_prompt("kbo/nearby", NEARBY_SYSTEM, kinds=label, kind_label=label),
            NEARBY_SYSTEM.replace("{kinds}", label).replace("{kind_label}", label),
        )
        expected = {
            "kbo/persona": "b60f18b8612ea555f75d976bb96a043bcfe050d79cb136d8ac47aad3c2e275d4",
            "kbo/content-rules": "99115d559181c8613096ece88b1967be1868a8a72978bd9aff626a8d0d71e3bf",
            "kbo/grounding-rules": "89d989050e23be8fd39723e5bb72d09c2a7cbe56d76c90a06cd9370ad4cd52c2",
            "kbo/tone-rules": "bb92cbb461e722d948231668bfa305ae29c04e4b0e161899d647faa7e12ac688",
            "kbo/attachment-evidence": "f9bc56d22d4ef6bb02b3e2267f14446bef60a9c87db3e37838e5e54da8b7f44e",
            "kbo/main": "f3f0a13ffbf16df27e4cf3058cc0ac4e74df1ab25651b233cb241902eec837c1",
            "kbo/baseball": "51befad751cd643f24a22d087fe25c383d4dac23ca0fa9a604ab25c7a2aa2516",
            "kbo/travel": "6a079258fc5b500a39f7918fd106487e493e75c2a43fc1588a5a7f756a26f6b9",
            "kbo/place": "b4ea180746e804bda33ffe39bf300fff040150e0924e18126840421aade7a5f0",
            "kbo/web": "2559f791eabafa1129ab5ebd59abc94e44d0a86a7831b477f88d858a8298d543",
            "kbo/highlight": "6a9f62e91d5057dd3705005248e83e361759a5660dec31932bc46fa20f714b5a",
            "kbo/club": "6692d96817e36077122eaae9f93abd6897c3419bfcf80711a3eeba3a45f3de7c",
            "kbo/club-community": "70673e7052d527c778b3211eb2c5f8be95b78644dd3a85cc479c99aee3e5096e",
            "kbo/venue": "80228dc66f075c3a6100895df1c8792cff85ad41b595dd12583fae71c850d0c6",
            "kbo/nearby": "aa6b7ef701a0b693063c5ef48e9deabe4b2f0f97c7e0ee6a62f7e06578f569f2",
            "kbo/course": "ec5f1cc6043b46513f385e32080b89d4cc2d15bf62ef7d640a93e0fff58acf11",
            "kbo/course-public": "0188bb6886f064f568b6d661bf9df51c627e4632616d04231fc623c948bf7022",
            "kbo/course-creation": "9ebd4815fc395a522e7f710146f7e7c541a35f9cdbff58477822fb3e0ae81de8",
            "kbo/course-editing": "ea235ee7c4fc6821e6b7385f0e0efd023f606ec15ff4ceac0fe259ee4658421d",
            "kbo/course-edit-choice": "af93ac925db5e6815cedfc30831812901319d55fffc2c05902136a8be33cd1cb",
            "kbo/course-grounding": "a8bcab75e72897baa96f06f7b7fae13cb9da94362f0be6436585fdfffdb30fc0",
            "kbo/course-quality-research": "d7b46ea91967055d9db91e66880ba70cc59743d54446ee81430d99f8b75a56c0",
            "kbo/course-evidence-memory": "7732f33741cd4195228a191ab2e3f2b1bf79abdd6bbce373d97c9b24b4b967a4",
            "kbo/course-profile-features": "91a23a2de4e04757aa688f560f61de34e8eba67d0c4ae45e51869baee49fb356",
            "kbo/lodging-requirements": "bbebe5df06985368d9d36537f820cdf93c891f86c55a433489318c917af479dd",
            "kbo/lodging-pages": "1b0af7178435d32262ea85de8672da5353c411e93ea5a414a44bfa797b27aa80",
        }
        catalog = dict(prompts.catalog())
        self.assertEqual(set(catalog), set(expected))
        for name, fallback in catalog.items():
            self.assertEqual(hashlib.sha256(fallback.encode("utf-8")).hexdigest(), expected[name], name)
            if name not in ("kbo/club", "kbo/nearby"):
                self.assertEqual(prompts.get_prompt(name, fallback), fallback)

    def test_missing_prompt_logs_one_line_per_ttl_and_silences_sdk(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        lf = MagicMock()
        lf.get_prompt.return_value = SimpleNamespace(is_fallback=True, compile=lambda **kw: "FB")
        sdk = logging.LogRecord("langfuse", logging.WARNING, "", 0, "Returning fallback prompt for '%s' due to fetch error: %s", ("kbo/x", "headers"), None)
        self.assertFalse(logging.getLogger("langfuse").filter(sdk))
        with patch.object(prompts.langfuse_tracing, "client", return_value=lf), self.assertLogs(prompts.log, "WARNING") as logs:
            prompts._fail_until.clear()
            prompts.get_prompt("kbo/x", "fallback")
            prompts.get_prompt("kbo/x", "fallback")
        self.assertEqual(len(logs.records), 1)

    def test_live_prompt_model_invoke_and_stream(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"
        live = SimpleNamespace(is_fallback=False, name="kbo/main", version=2, compile=lambda **kw: "LIVE")
        lf = MagicMock()
        lf.get_prompt.return_value = live

        class RecordingHandler(BaseCallbackHandler):
            def __init__(self):
                super().__init__()
                self._runs = {}
                self.linked = []

            def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
                handler = self

                def update(prompt=None, **kw):
                    handler.linked.append(prompt)

                self._runs[run_id] = SimpleNamespace(update=update)

        recorder = RecordingHandler()
        model = GenericFakeChatModel(messages=iter([AIMessage("invoke-ok"), AIMessage("stream-ok")]))
        request = ModelRequest(
            model=model, messages=[HumanMessage("hi")], system_message=SystemMessage("rules"),
            tools=[], state={"decision": {"allowed": True, "capabilities": []}},
        )

        def run_bound(req):
            settings = dict(req.model_settings or {})
            bound = req.model.bind(**settings) if settings else req.model
            handler, config = langfuse_tracing.callback_config()
            invoke_out = bound.invoke(req.messages, config=config)
            stream_out = list(bound.stream(req.messages, config=config))
            return invoke_out, stream_out

        with patch.object(langfuse_tracing, "client", return_value=lf), \
                patch("langfuse.langchain.CallbackHandler", return_value=recorder):
            invoke_out, stream_chunks = JevGuidelineMiddleware("RULES").wrap_model_call(request, run_bound)
        self.assertEqual(invoke_out.content, "invoke-ok")
        self.assertEqual("".join(chunk.content for chunk in stream_chunks), "stream-ok")
        self.assertTrue(recorder.linked)
        self.assertTrue(all(item is live for item in recorder.linked))

    def test_preview_hits_truncation_keeps_valid_json(self):
        rows = [{"doc_id": f"d{i}", "score": 0.5, "content": "가" * 400} for i in range(12)]
        text = langfuse_tracing.preview_hits(rows)
        parsed = json.loads(text)
        self.assertTrue(parsed)
        self.assertLessEqual(len(text), langfuse_tracing.PREVIEW_CHARS)
        self.assertTrue(all("preview" in item for item in parsed))

    def test_search_span_without_keys_is_noop(self):
        seen = []
        result = langfuse_tracing.trace_search("club.retrieval.search", "q", lambda: seen.append(1) or ["hit"], lambda rows: "no")
        self.assertEqual(result, ["hit"])
        self.assertEqual(seen, [1])


class PromptClockTests(SimpleTestCase):
    """한 invocation 의 model 호출은 같은 시스템 프롬프트를 보내야 prompt cache 를 읽는다."""

    def setUp(self):
        _clear_langfuse_env()
        ticks = count()  # 시계를 읽을 때마다 1초씩 흐른다
        clock = patch.object(jev_guidelines, "datetime")
        clock.start().now.side_effect = lambda tz: datetime(2026, 12, 22, 14, tzinfo=tz) + timedelta(seconds=next(ticks))
        self.addCleanup(clock.stop)

    def _invoke(self, run_jev, state):
        model = ScriptedModel(script=[call("get_stadium", {}, "1"), AIMessage("답")], calls=[])
        agent = build_agent(model, [fake_tools([])["get_stadium"]], "", run_jev=run_jev)
        with patch.object(jev_guidelines, "classify", return_value={"allowed": True, "capabilities": []}):
            out = agent.invoke(state)
        return out, [c["system"] for c in model.calls]

    def test_time_is_fixed_within_an_invocation_and_renewed_by_the_next(self):
        for run_jev in (False, True):  # 전문·메인 에이전트
            with self.subTest(run_jev=run_jev):
                out, first = self._invoke(run_jev, {"messages": [HumanMessage("q")],
                                                    "decision": {"allowed": True, "capabilities": []}})
                self.assertEqual(len(first), 2)
                self.assertEqual(first[0], first[1])
                self.assertIn(f"현재 한국 시각은 {out['turn_time']} 이다.", first[0])
                # 이전 턴 시각이 든 state 를 그대로 이어받아도 새 시각으로 덮어쓴다.
                again, second = self._invoke(run_jev, {**out, "messages": [*out["messages"], HumanMessage("다음")]})
                self.assertGreater(again["turn_time"], out["turn_time"])
                self.assertIn(f"현재 한국 시각은 {again['turn_time']} 이다.", second[0])
                self.assertEqual(second[0], second[1])

    def test_middleware_alone_uses_current_time(self):
        request = ModelRequest(model=ScriptedModel(script=[], calls=[]), messages=[HumanMessage("q")], tools=[],
                               state={"decision": {"allowed": True, "capabilities": []}})
        system = JevGuidelineMiddleware("").wrap_model_call(request, lambda r: r.system_message.content)
        self.assertIn("현재 한국 시각은 2026-12-22T14:00:00+09:00 이다.", system)


class SyncPromptsTests(SimpleTestCase):
    def setUp(self):
        _clear_langfuse_env()
        self.addCleanup(_clear_langfuse_env)
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-test"
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-test"
        os.environ["LANGFUSE_HOST"] = "http://127.0.0.1:3100"

    def _lf(self, existing=None):
        lf = MagicMock()
        store = dict(existing or {})

        def list_prompts(name=None, limit=50):
            row = store.get(name)
            labels = []
            if row is not None:
                for prompt in row.values():
                    labels.extend(getattr(prompt, "labels", None) or [])
            data = [] if row is None else [SimpleNamespace(name=name, versions=sorted(row), labels=labels)]
            return SimpleNamespace(data=data)

        def get_prompt(name, version=None, resolve=False):
            from urllib.parse import unquote
            return store[unquote(name)][version]

        def create_prompt(*, name, prompt, labels=None, type="text"):
            versions = store.setdefault(name, {})
            version = (max(versions) if versions else 0) + 1
            versions[version] = SimpleNamespace(prompt=prompt, labels=list(labels or []), version=version)
            return versions[version]

        lf.api.prompts.list.side_effect = list_prompts
        lf.api.prompts.get.side_effect = get_prompt
        lf.create_prompt.side_effect = create_prompt
        lf._store = store
        return lf

    def test_dry_run_lists_targets_without_writing(self):
        lf = self._lf()
        out = StringIO()
        with patch.object(langfuse_tracing, "client", return_value=lf), \
                patch("llm.management.commands.sync_prompts.prompts.catalog", return_value=(("kbo/main", "MAIN"),)):
            call_command("sync_prompts", dry_run=True, stdout=out)
        self.assertEqual(out.getvalue().split(), ["kbo/main"])
        lf.create_prompt.assert_not_called()

    def test_first_upload_sets_production_and_same_text_is_idempotent(self):
        lf = self._lf()
        with patch.object(langfuse_tracing, "client", return_value=lf), \
                patch("llm.management.commands.sync_prompts.prompts.catalog", return_value=(("kbo/main", "MAIN"),)):
            call_command("sync_prompts")
            call_command("sync_prompts")
        self.assertEqual(lf.create_prompt.call_count, 1)
        self.assertEqual(lf.create_prompt.call_args.kwargs["labels"], ["production"])
        self.assertEqual(lf._store["kbo/main"][1].prompt, "MAIN")

    def test_changed_text_does_not_move_production(self):
        existing = {"kbo/main": {1: SimpleNamespace(prompt="OLD", labels=["production"], version=1)}}
        lf = self._lf(existing)
        with patch.object(langfuse_tracing, "client", return_value=lf), \
                patch("llm.management.commands.sync_prompts.prompts.catalog", return_value=(("kbo/main", "NEW"),)):
            call_command("sync_prompts")
        self.assertEqual(lf.create_prompt.call_count, 1)
        self.assertEqual(lf.create_prompt.call_args.kwargs["labels"], [])
        self.assertEqual(lf._store["kbo/main"][1].labels, ["production"])
        self.assertEqual(lf._store["kbo/main"][2].prompt, "NEW")

    def test_get_encodes_slash_and_reads_list_labels(self):
        existing = {"kbo/main": {1: SimpleNamespace(prompt="OLD", labels=["production"], version=1)}}
        lf = self._lf(existing)
        with patch.object(langfuse_tracing, "client", return_value=lf), \
                patch("llm.management.commands.sync_prompts.prompts.catalog", return_value=(("kbo/main", "NEW"),)):
            call_command("sync_prompts")
        names = [call.args[0] for call in lf.api.prompts.get.call_args_list]
        self.assertTrue(names)
        self.assertTrue(all(name == "kbo%2Fmain" for name in names))
        self.assertEqual(lf.api.prompts.get.call_count, 1)
        self.assertEqual(lf.create_prompt.call_args.kwargs["labels"], [])
