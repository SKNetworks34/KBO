from llm.service import llmops_prompts
from llm.views.llmops_admin import LlmopsAdminView


class LlmopsPromptCatalogView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.catalog(request.query_params))


class LlmopsPromptDetailView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.detail(request.query_params))


class LlmopsPromptPreviewView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.promote_preview(request.query_params))


class LlmopsPromptLabelsView(LlmopsAdminView):
    def post(self, request):
        return self.handle(lambda: llmops_prompts.set_labels(request.user, request.data))


class LlmopsPromptVersionView(LlmopsAdminView):
    def post(self, request):
        return self.handle(lambda: llmops_prompts.create_version(request.user, request.data))


class LlmopsPlaygroundView(LlmopsAdminView):
    def get(self, request):
        return self.handle(llmops_prompts.playground_config, needs_langfuse=False)


class LlmopsPlaygroundRunView(LlmopsAdminView):
    def post(self, request):
        return self.handle(lambda: llmops_prompts.run_playground(request.user, request.data))


class LlmopsPromptReplayView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_prompts.replay_input(request.query_params.get("trace"), request.query_params.get("obs")))
