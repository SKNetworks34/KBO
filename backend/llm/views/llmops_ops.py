import logging

from llm.service import llmops_ops
from llm.views.llmops_admin import LlmopsAdminView

log = logging.getLogger(__name__)


def _audit(request, action):
    log.info("llmops ops user=%s action=%s", getattr(request.user, "pk", None), action)


class LlmopsOpsRulesView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: {"results": llmops_ops.list_rules()}, needs_langfuse=False)

    def post(self, request):
        def create():
            row = llmops_ops.save_rule(request.data or {})
            _audit(request, f"rule-create:{row['id']}")
            return row
        return self.handle(create, status=201, needs_langfuse=False)


class LlmopsOpsRuleView(LlmopsAdminView):
    def post(self, request, rule_id):
        data = request.data or {}

        def change():
            if data.get("delete") is True or data.get("action") == "delete":
                llmops_ops.delete_rule(rule_id)
                _audit(request, f"rule-delete:{rule_id}")
                return {"deleted": True}
            row = llmops_ops.save_rule(data, rule_id)
            _audit(request, f"rule-update:{rule_id}")
            return row
        return self.handle(change, needs_langfuse=False)


class LlmopsOpsAlertsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: {"results": llmops_ops.list_events(request.query_params.get("limit"))}, needs_langfuse=False)


class LlmopsOpsAnomaliesView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_ops.anomalies(request.query_params))


class LlmopsOpsTopicsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_ops.topics(request.query_params))

    def post(self, request):
        def refresh():
            payload = llmops_ops.topics({**(request.data or {}), **request.query_params.dict()}, refresh=True)
            _audit(request, "topics-refresh")
            return payload
        return self.handle(refresh)
