from rest_framework.response import Response
from rest_framework.views import APIView

from llm.service import langfuse_admin
from llm.views.feedback import SuperuserOnly


class LlmopsAdminView(APIView):
    permission_classes = [SuperuserOnly]

    def handle(self, request, loader):
        if not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        try:
            return Response(loader())
        except langfuse_admin.LangfuseAdminError as exc:
            body = {"configured": True, "detail": str(exc)}
            if exc.status == 503:
                body["configured"] = False
            return Response(body, status=exc.status)


class LlmopsOverviewView(LlmopsAdminView):
    def get(self, request):
        return self.handle(request, lambda: langfuse_admin.overview(request.query_params))


class LlmopsTraceListView(LlmopsAdminView):
    def get(self, request):
        return self.handle(request, lambda: langfuse_admin.list_traces(request.query_params))


class LlmopsTraceDetailView(LlmopsAdminView):
    def get(self, request, trace_id):
        return self.handle(request, lambda: langfuse_admin.trace_detail(trace_id))


class LlmopsLogsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(request, lambda: langfuse_admin.logs(request.query_params))


class LlmopsPromptsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(request, lambda: langfuse_admin.prompts(request.query_params))
