"""미들웨어 2: 동적 도구 할당 + 실행 직전 allowlist. 요청 state 만 읽고 캐시된 agent/도구 배열은 바꾸지 않는다."""
import json
import os

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

# llm.tools.assistant 에서 옮겨온 도구. 요청 상태(구장 hint·질문·대화·출발지)를 ContextVar(request_state)로 읽는다.
MIGRATED_TOOLS = frozenset({"get_ticket_policy", "search_nearby_places", "plan_course"})


def request_args(state, *, course=False):
    """V2 state → request_state(hint, question, history). 도구 호출마다 새 상태라 동시 요청·캐시 agent 와 안 섞인다."""
    from llm.tools.assistant import to_stadium_code
    turns = [m for m in state.get("messages") or [] if isinstance(m, HumanMessage)
             or (isinstance(m, AIMessage) and not m.tool_calls and m.text)]
    last = next((i for i in range(len(turns) - 1, -1, -1) if isinstance(turns[i], HumanMessage)), None)
    question = turns[last].text if last is not None else ""
    history = [{"role": "user" if isinstance(m, HumanMessage) else "assistant", "content": m.text,
                **({"planning_questions": m.response_metadata["planning_questions"]}
                   if course and isinstance(m, AIMessage) and m.response_metadata.get("planning_questions") else {})}
               for m in turns[:last or 0][-20:]]
    stadium = (state.get("context") or {}).get("stadium")
    return (to_stadium_code(stadium) if stadium else None), question, history


# JEV capability → 기존 llm/tools 실제 도구 이름 (선행 도구 포함). 키는 jev_guidelines.CAPABILITIES 와 같다.
CAPABILITY_TOOLS = {
    "web_research": ("ask_web_research",),
    "schedule": ("get_games",),
    "standings": ("get_standings",),
    "players": ("search_players",),
    "highlight": ("ask_highlight",),
    "baseball_stats": ("get_baseball_schema", "execute_baseball_select"),
    "rules": ("search_kbo_documents",),
    "stadium_info": (
        "get_stadiums", "get_stadium", "get_seat_zones", "get_seat_views", "get_seat_maps", "get_ticket_prices",
        "get_ticket_policies", "get_ticket_policy", "get_food_stores", "get_facilities", "get_stadium_contents", "get_transport", "search_kbo_documents",
    ),
    "carry_in": ("get_stadium", "search_kbo_documents"),
    "parking_transport": ("get_stadium", "get_transport", "search_kbo_documents"),
    "community": ("search_community_posts", "get_prediction_games", "get_games"),
    "nearby_places": ("get_stadium", "search_places", "search_documents_tool", "ask_travel_research"),
    "tourism": ("get_stadium", "search_tourism", "search_nearby_places", "search_documents_tool"),
    "directions": ("get_stadium", "search_places", "get_directions"),  # 출발지(역 등) 좌표 확인용 search_places
    "courses": ("search_courses", "get_course"),
    "weather": ("get_games", "get_stadium", "get_weather"),
    "day_plan": ("ask_baseball", "ask_travel_research", "ask_place_data", "get_directions", "ask_course"),
}


def stable_prefix() -> bool:
    """#17 비교용 스위치(기본 꺼짐). 켜면 메인 요청의 도구 정의와 시스템 프롬프트를 질문마다 같게 보내 prompt cache 를 잇는다.
    측정이 끝나면 한쪽과 함께 지운다."""
    return os.getenv("PROMPT_CACHE_STABLE_PREFIX", "false").lower() == "true"


class DynamicToolMiddleware(AgentMiddleware):
    def __init__(self, role_tools, capability_tools=None, fixed_tools=()):
        super().__init__()
        self.role_tools = frozenset(role_tools)
        self.capability_tools = capability_tools  # None 이면 역할 고정 도구 묶음 그대로
        self.fixed_tools = self.role_tools & frozenset(fixed_tools)

    def allowed(self, state) -> frozenset:
        if self.capability_tools is None:
            return self.role_tools
        decision = state.get("decision") or {}
        if decision.get("allowed") is not True:
            return frozenset()
        capabilities = set(decision.get("capabilities") or ()) | set(state.get("tool_group_ids") or ())
        allowed = self.fixed_tools | (self.role_tools & {n for c in capabilities for n in self.capability_tools.get(c, ())})
        if state.get("attachment_web_call_id") and not state.get("attachment_web_done"):
            allowed = allowed | (self.role_tools & {"jev_read_body"})
        return allowed

    def wrap_model_call(self, request, handler):
        allowed = self.allowed(request.state)
        if self.course_called(request.state):
            allowed = allowed - {"ask_course", "ask_travel_research", "search_documents_tool"}
        tools = [t for t in request.tools if getattr(t, "name", None) in allowed]
        if self.capability_tools is not None and stable_prefix():  # 메인: 정의는 모두 보내고 쓸 수 있는 이름만 좁힌다
            return handler(request.override(tool_choice={
                "type": "allowed_tools", "mode": "auto", "tools": [{"type": "function", "name": t.name} for t in tools]}))
        return handler(request.override(tools=tools))

    @staticmethod
    def course_called(state):
        for message in reversed(state.get("messages") or []):
            if isinstance(message, HumanMessage):
                break
            # limiter가 실행 전에 넣은 중복 거절은 실제 전문 위임 결과가 아니다.
            if isinstance(message, ToolMessage) and message.name == "ask_course" and (message.status != "error" or isinstance(message.artifact, list)):
                return True
        return False

    def wrap_tool_call(self, request, handler):
        from llm.v2.agent.browser_research import allow_new_source_search, attachment_read_results
        token = allow_new_source_search.set(False)
        retained = attachment_read_results.set(request.state.get("attachment_read_results") or {})
        try:
            return self._tool_call(request, handler)
        finally:
            attachment_read_results.reset(retained)
            allow_new_source_search.reset(token)

    async def awrap_tool_call(self, request, handler):
        # Existing tools are synchronous; LangChain's worker threads copy the current context.
        import asyncio
        return await asyncio.to_thread(self.wrap_tool_call, request, lambda req: asyncio.run(handler(req)))

    def _tool_call(self, request, handler):
        name = request.tool_call["name"]
        invalid_attachment_call = (self.capability_tools is not None and name == "jev_read_body" and
                                   (request.tool_call["id"] != request.state.get("attachment_web_call_id")
                                    or request.tool_call.get("args") != {}))
        if invalid_attachment_call or name not in self.allowed(request.state) or (self.course_called(request.state) and name in {"ask_course", "ask_travel_research", "search_documents_tool"}):
            return ToolMessage(
                content=f"허용되지 않은 도구입니다: {name}", tool_call_id=request.tool_call["id"], name=name, status="error",
            )
        if name == "jev_read_body" and self.capability_tools is None:
            # 내부 읽기가 일시 오류 복구를 소유한다. 모델이 같은 실패 읽기를 다시 실행하지 않는다.
            failed = set()
            for message in reversed(request.state.get("messages") or []):
                if isinstance(message, HumanMessage):
                    break
                if isinstance(message, ToolMessage) and message.name == name and message.status == "error":
                    failed.add(message.tool_call_id)
                if isinstance(message, AIMessage) and any(
                        call["id"] in failed and call["name"] == name and call.get("args") == request.tool_call.get("args")
                        for call in message.tool_calls):
                    return ToolMessage("본문 확보 실패: 추가 읽기 없이 필요한 본문 텍스트를 메인에 반환하세요.",
                                       tool_call_id=request.tool_call["id"], name=name, status="error")
        if name in MIGRATED_TOOLS:
            from llm.tools.assistant import request_state
            from llm.v2.agent.course_output import public_course
            context = request.state.get("context") or {}
            with request_state(*request_args(request.state, course=name == "plan_course"), origin=context.get("origin"), route_path=context.get("routePath"), current_course=context.get("currentCourse")) as state:
                state["course_memory"] = request.state.get("course_memory", {})
                state["course_request"] = (request.state.get("decision") or {}).get("course_request")
                result = handler(request)
                if name == "plan_course" and isinstance(result, ToolMessage) and result.status != "error":
                    course = public_course(state.get("course"))
                    artifact = {"course": course} if course else {}
                    outcome = state.get("course") or {}
                    if course:
                        from .course_answer import course_text
                        if direct := course_text(outcome):
                            artifact["course_direct_answer"] = direct
                    if outcome.get("lodgingAssessments"):
                        result = result.model_copy(update={"content": str(result.content)
                            + "\n\n숙박 판정 보조정보(최종 답변에 상세 JSON을 출력하지 않음): "
                            + json.dumps(outcome["lodgingAssessments"], ensure_ascii=False)})
                    if outcome.get("timing"):
                        artifact["course_timing"] = outcome["timing"]
                    if outcome.get("courseHistoryReset"):
                        artifact["course_history_reset"] = True
                    if outcome.get("evidenceHandled"):
                        artifact["course_evidence_handled"] = True
                    if outcome.get("route", "").startswith("course:edit"):
                        artifact["course_edit_handled"] = True
                    if "courseMemory" in outcome:
                        artifact["course_memory"] = outcome["courseMemory"]
                    if artifact:
                        result = result.model_copy(update={"artifact": artifact})
                return result
        result = handler(request)
        if name == "present_planning_questions" and isinstance(result, ToolMessage) and result.status != "error":
            from llm.v2.agent.chat_ui import with_place_links
            if payload := with_place_links(result.artifact, request.state):
                result = result.model_copy(update={"artifact": payload})
        return result
