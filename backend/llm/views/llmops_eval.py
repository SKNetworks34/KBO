from llm.service import llmops_eval
from llm.views.llmops_admin import LlmopsAdminView


class LlmopsEvalQueueView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: {**llmops_eval.list_queue(request.user), "jev_check": llmops_eval.jev_check()})


class LlmopsEvalQueueItemView(LlmopsAdminView):
    def post(self, request, item_id):
        return self.handle(lambda: llmops_eval.open_item(item_id, request.user))

    def delete(self, request, item_id):
        return self.handle(lambda: llmops_eval.release_lock(item_id, request.user))


class LlmopsEvalReviewView(LlmopsAdminView):
    def post(self, request, item_id):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(lambda: llmops_eval.submit_review(
            item_id, request.user, data.get("verdict"), data.get("memo") or "", data.get("change") is True,
        ))


class LlmopsEvalRulesView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: {"configured": True, "rules": llmops_eval.rules()})

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(lambda: {"configured": True, "rules": llmops_eval.save_rules(data.get("rules") or data, request.user)})


class LlmopsEvalQueueAddView(LlmopsAdminView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(lambda: llmops_eval.queue_trace(data.get("trace_id"), request.user), status=201)


class LlmopsEvalDatasetsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(llmops_eval.list_datasets)


class LlmopsEvalDatasetDetailView(LlmopsAdminView):
    def get(self, request, name):
        return self.handle(lambda: llmops_eval.dataset_detail(name))


class LlmopsEvalDatasetPreviewView(LlmopsAdminView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(lambda: llmops_eval.preview_dataset_item(data.get("trace_id")))


class LlmopsEvalDatasetAddView(LlmopsAdminView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(lambda: llmops_eval.save_dataset_item(request.user, data), status=201)


class LlmopsEvalExperimentsView(LlmopsAdminView):
    def get(self, request):
        return self.handle(llmops_eval.list_experiments)

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(lambda: llmops_eval.run_experiment_job(
            data.get("dataset"), data.get("prompt_label") or "production", request.user, data.get("baseline"),
        ))


class LlmopsEvalCompareView(LlmopsAdminView):
    def get(self, request):
        return self.handle(lambda: llmops_eval.compare_experiments(
            request.query_params.get("baseline"), request.query_params.get("candidate"),
        ))


class LlmopsEvalJudgeView(LlmopsAdminView):
    def get(self, request):
        return self.handle(llmops_eval.judge_status)

    def post(self, request):
        return self.handle(lambda: llmops_eval.run_judge(request.user))
