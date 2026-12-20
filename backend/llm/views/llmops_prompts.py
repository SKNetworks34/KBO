from rest_framework.response import Response
from rest_framework.views import APIView

from llm.service import langfuse_admin, llmops_prompts
from llm.views.feedback import SuperuserOnly


class LlmopsPromptsView(APIView):
    permission_classes = [SuperuserOnly]

    def handle(self, loader, configured=True):
        if configured and not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        try:
            return Response(loader())
        except langfuse_admin.LangfuseAdminError as exc:
            body = {"configured": True, "detail": str(exc)}
            if exc.status == 503:
                body["configured"] = False
            return Response(body, status=exc.status)


class LlmopsPromptCatalogView(LlmopsPromptsView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.catalog(request.query_params))


class LlmopsPromptDetailView(LlmopsPromptsView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.detail(request.query_params))


class LlmopsPromptPreviewView(LlmopsPromptsView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.promote_preview(request.query_params))


class LlmopsPromptLabelsView(LlmopsPromptsView):
    def patch(self, request):
        return self.handle(lambda: llmops_prompts.set_labels(request.user, request.data))


class LlmopsPromptVersionView(LlmopsPromptsView):
    def post(self, request):
        return self.handle(lambda: llmops_prompts.create_version(request.user, request.data))


class LlmopsPlaygroundView(LlmopsPromptsView):
    def get(self, request):
        return self.handle(llmops_prompts.playground_config, configured=False)


class LlmopsPlaygroundRunView(LlmopsPromptsView):
    def post(self, request):
        return self.handle(lambda: llmops_prompts.run_playground(request.user, request.data))


class LlmopsPromptReplayView(LlmopsPromptsView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.replay_input(request.query_params.get("trace"), request.query_params.get("obs")))
