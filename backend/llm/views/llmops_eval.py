from rest_framework.response import Response
from rest_framework.views import APIView

from llm.service import langfuse_admin, llmops_eval
from llm.views.feedback import SuperuserOnly


class LlmopsEvalView(APIView):
    permission_classes = [SuperuserOnly]

    def handle(self, request, loader, status=200):
        if not langfuse_admin.configured():
            return Response({"configured": False, "detail": "Langfuse가 설정되지 않았습니다."}, status=503)
        try:
            return Response(loader(), status=status)
        except llmops_eval.LlmopsEvalError as exc:
            body = {"configured": True, "detail": str(exc)}
            if exc.status == 503:
                body["configured"] = False
            return Response(body, status=exc.status)
        except langfuse_admin.LangfuseAdminError as exc:
            body = {"configured": True, "detail": str(exc)}
            if exc.status == 503:
                body["configured"] = False
            return Response(body, status=exc.status)


class LlmopsEvalQueueView(LlmopsEvalView):
    def get(self, request):
        return self.handle(request, llmops_eval.list_queue)


class LlmopsEvalQueueItemView(LlmopsEvalView):
    def post(self, request, item_id):
        return self.handle(request, lambda: llmops_eval.open_item(item_id, request.user))


class LlmopsEvalReviewView(LlmopsEvalView):
    def post(self, request, item_id):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(request, lambda: llmops_eval.submit_review(
            item_id, request.user, data.get("verdict"), data.get("memo") or "",
        ))


class LlmopsEvalRulesView(LlmopsEvalView):
    def get(self, request):
        return self.handle(request, lambda: {"configured": True, "rules": llmops_eval.rules()})

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(request, lambda: {"configured": True, "rules": llmops_eval.save_rules(data.get("rules") or data, request.user)})


class LlmopsEvalQueueAddView(LlmopsEvalView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(request, lambda: llmops_eval.queue_trace(data.get("trace_id"), request.user), status=201)


class LlmopsEvalDatasetsView(LlmopsEvalView):
    def get(self, request):
        return self.handle(request, llmops_eval.list_datasets)


class LlmopsEvalDatasetDetailView(LlmopsEvalView):
    def get(self, request, name):
        return self.handle(request, lambda: llmops_eval.dataset_detail(name))


class LlmopsEvalDatasetAddView(LlmopsEvalView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(request, lambda: llmops_eval.add_dataset_item(
            request.user, data.get("dataset") or "kbo-feedback-reviewed", data.get("trace_id"), data.get("item_id"),
        ), status=201)


class LlmopsEvalExperimentsView(LlmopsEvalView):
    def get(self, request):
        return self.handle(request, llmops_eval.list_experiments)

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        return self.handle(request, lambda: llmops_eval.run_experiment_job(
            data.get("dataset"), data.get("prompt_label") or "production", request.user, data.get("baseline"),
        ))


class LlmopsEvalCompareView(LlmopsEvalView):
    def get(self, request):
        return self.handle(request, lambda: llmops_eval.compare_experiments(
            request.query_params.get("baseline"), request.query_params.get("candidate"),
        ))


class LlmopsEvalJudgeView(LlmopsEvalView):
    def get(self, request):
        return self.handle(request, llmops_eval.judge_status)

    def post(self, request):
        return self.handle(request, lambda: llmops_eval.run_judge(request.user))
