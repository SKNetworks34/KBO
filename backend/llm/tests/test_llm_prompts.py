"""Prompt registry fallback, sync_prompts rules, and search-span no-op. Langfuse is mocked."""
import os
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import SimpleTestCase
from langchain.agents.middleware import ModelRequest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from llm.service import langfuse_tracing, prompts
from llm.v2.middleware.jev_guidelines import JevGuidelineMiddleware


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
        from llm.v2.agent.baseball_sub_agent import BASEBALL_RULES
        from llm.v2.agent.common import SPECIALIST_RULE_SUFFIX
        from llm.v2.agent.highlight_sub_agent import HIGHLIGHT_RULES
        from llm.v2.agent.place_sub_agent import PLACE_DATA_RULES
        from llm.v2.agent.travel_sub_agent import TRAVEL_RESEARCH_RULES
        from llm.v2.agent.web_sub_agent import RULES as WEB_RULES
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
        specialists = {
            "kbo/baseball": BASEBALL_RULES,
            "kbo/travel": TRAVEL_RESEARCH_RULES,
            "kbo/place": PLACE_DATA_RULES,
            "kbo/web": WEB_RULES,
            "kbo/highlight": HIGHLIGHT_RULES,
        }
        catalog = dict(prompts.catalog())
        for name, fallback in catalog.items():
            if name in specialists:
                self.assertEqual(fallback, specialists[name] + SPECIALIST_RULE_SUFFIX)
                self.assertEqual(prompts.get_prompt(name, fallback), fallback)
            elif name not in ("kbo/club", "kbo/nearby"):
                self.assertEqual(prompts.get_prompt(name, fallback), fallback)
        self.assertEqual(len(catalog), 26)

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

    def test_search_span_without_keys_is_noop(self):
        seen = []
        result = langfuse_tracing.trace_search("club.retrieval.search", "q", lambda: seen.append(1) or ["hit"], lambda rows: "no")
        self.assertEqual(result, ["hit"])
        self.assertEqual(seen, [1])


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
