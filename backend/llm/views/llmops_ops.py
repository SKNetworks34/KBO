import logging

from rest_framework.response import Response
from rest_framework.views import APIView

from llm.service import langfuse_admin, llmops_ops
from llm.views.feedback import SuperuserOnly

log = logging.getLogger(__name__)


def _audit(request, action):
    log.info("llmops ops user=%s action=%s", getattr(request.user, "pk", None), action)


class LlmopsOpsBase(APIView):
    permission_classes = [SuperuserOnly]

    def fail(self, exc):
        if isinstance(exc, llmops_ops.OpsError):
            return Response({"detail": str(exc)}, status=exc.status)
        if isinstance(exc, langfuse_admin.LangfuseAdminError):
            body = {"configured": exc.status != 503, "detail": str(exc)}
            if exc.status == 503:
                body["configured"] = False
            return Response(body, status=exc.status)
        raise exc


class LlmopsOpsRulesView(LlmopsOpsBase):
    def get(self, request):
        return Response({"results": llmops_ops.list_rules()})

    def post(self, request):
        try:
            row = llmops_ops.save_rule(request.data or {})
        except llmops_ops.OpsError as exc:
            return self.fail(exc)
        _audit(request, f"rule-create:{row['id']}")
        return Response(row, status=201)


class LlmopsOpsRuleView(LlmopsOpsBase):
    def post(self, request, rule_id):
        data = request.data or {}
        try:
            if data.get("delete") is True or data.get("action") == "delete":
                llmops_ops.delete_rule(rule_id)
                _audit(request, f"rule-delete:{rule_id}")
                return Response({"deleted": True})
            row = llmops_ops.save_rule(data, rule_id)
        except llmops_ops.OpsError as exc:
            return self.fail(exc)
        _audit(request, f"rule-update:{rule_id}")
        return Response(row)


class LlmopsOpsAlertsView(LlmopsOpsBase):
    def get(self, request):
        return Response({"results": llmops_ops.list_events(request.query_params.get("limit"))})


class LlmopsOpsAnomaliesView(LlmopsOpsBase):
    def get(self, request):
        if not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        try:
            return Response(llmops_ops.anomalies(request.query_params))
        except (llmops_ops.OpsError, langfuse_admin.LangfuseAdminError) as exc:
            return self.fail(exc)


class LlmopsOpsTopicsView(LlmopsOpsBase):
    def get(self, request):
        if not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        try:
            return Response(llmops_ops.topics(request.query_params))
        except (llmops_ops.OpsError, langfuse_admin.LangfuseAdminError) as exc:
            return self.fail(exc)

    def post(self, request):
        if not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        params = {**(request.data or {}), **request.query_params.dict()}
        try:
            payload = llmops_ops.topics(params, refresh=True)
        except (llmops_ops.OpsError, langfuse_admin.LangfuseAdminError) as exc:
            return self.fail(exc)
        _audit(request, "topics-refresh")
        return Response(payload)
