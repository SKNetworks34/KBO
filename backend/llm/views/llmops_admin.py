from rest_framework.response import Response
from rest_framework.views import APIView

from llm.service import langfuse_admin, llmops_agents
from llm.views.feedback import SuperuserOnly


class LlmopsAdminView(APIView):
    """Shared by every LLMOps admin view: superuser only, one error shape."""
    permission_classes = [SuperuserOnly]

    def handle(self, loader, status=200, needs_langfuse=True):
        if needs_langfuse and not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        try:
            return Response(loader(), status=status)
        except langfuse_admin.LangfuseAdminError as exc:
            return Response({"configured": exc.status != 503, "detail": str(exc)}, status=exc.status)


class LlmopsOverviewView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: langfuse_admin.overview(request.query_params))


class LlmopsAgentsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_agents.agents_report(request.query_params))


class LlmopsClassifierView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_agents.classifier_report(request.query_params))


class LlmopsTraceListView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: langfuse_admin.list_traces(request.query_params))


class LlmopsTraceDetailView(LlmopsAdminView):
    def get(self, request, trace_id):
        return self.handle(lambda: langfuse_admin.trace_detail(trace_id))


class LlmopsLogsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: langfuse_admin.logs(request.query_params))
