"""V2 채팅 턴: 메인 Agent 그래프(checkpointer 없음)의 공개 답변 청크·도구 진행을 SSE 로 흘리고 대화 state 에 저장한다."""
import logging
from contextlib import closing

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from llm.enum import ChatRole, PublicChatEvent, PublicToolStatus, TurnStatus
from llm.serializer.message import _public_tool, project_history, tool_summary, tool_title
from llm.service import chat_runs, usage
from llm.service.chat_thread import ChatThread
from llm.v2.agent.chat_ui import public_ui

log = logging.getLogger(__name__)


def _model_history(messages, turns):
    """다음 모델 입력용 projection: 완료된 턴의 질문/최종 답변만."""
    # Preserve server-produced choices as metadata for the course interpreter;
    # model-visible text and the other specialists' input remain unchanged.
    raw = {m.id: m for m in messages}
    return [
        raw[item["id"]] if item["role"] == ChatRole.USER else AIMessage(item["content"] + ("\n" if item.get("planning", {}).get("questions") else "") + "\n".join(
            q["question"] + ": " + " / ".join(q["choices"]) for q in item.get("planning", {}).get("questions", [])),
            response_metadata={"planning_questions": item["planning"]["questions"]} if item.get("planning", {}).get("questions") else {})
        for item in project_history(messages, turns) if item["status"] == TurnStatus.COMPLETED and not item.get("answer_deleted")
    ]


def _citation_links(message, sources=()):
    """Render one deduplicated source footer for native citations and accepted originals."""
    from urllib.parse import urlsplit, quote
    links, seen = [], set()
    annotations = [annotation for block in message.content if isinstance(block, dict)
                   for annotation in block.get("annotations") or []
                   if isinstance(annotation, dict) and annotation.get("type") == "url_citation"] if isinstance(message.content, list) else []
    for source in [*annotations, *sources]:
        url = source.get("url", "")
        if not isinstance(url, str) or not url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
            continue
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
                continue
            parsed.port  # Reject malformed authority, not just malformed schemes.
        except ValueError:
            continue
        if url in seen:
            continue
        seen.add(url)
        destination = quote(url, safe=':/?&=#%+~@!$;,*')
        # ponytail: deliberately repeat model inline links; dedup them only with a proper Markdown parser.
        title = str(source.get("title") or parsed.hostname)
        title = " ".join(title.split()).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("<", "&lt;").replace(">", "&gt;")
        links.append(f"[{title}]({destination})")
    return "\n\n출처: " + " · ".join(links) if links else ""


def _frames(graph_input, run, session=None):
    """메인 Agent 그래프를 checkpointer 없이 subgraphs=True 로 돌려 공개 (event, data) 만 흘린다. 대화 state 쓰기는 finish 만 한다.

    - delta: 메인 model 텍스트 청크는 모두(도구 호출과 같은 호출의 머리말 포함) 바로 흘린다. 하위 Agent(ask_* 안쪽,
      namespace "tools:<task>") model 텍스트는 parent_id = 그 하위 Agent 를 부른 ask_* tool_call_id 로 흘린다.
      parent_id 는 sub_agents._delegate 가 하위 실행 config metadata 에 싣고, namespace 첫 칸별로 기억한다.
    - 저장 답변 run["answer"] = 메인(ns=()) update 의 도구 호출 없는 AI 답. 마지막 도구 호출 뒤 흘린 텍스트가 없으면
      (JEV 거절·비스트리밍 답) 그 답을 한 번에 흘린다.
    - tool: 메인·하위 Agent 의 실제 도구 호출 running → ToolMessage 로 completed/failed. 인자·결과는 싣지 않는다.
      메인 호출/결과 원본(하위 대화는 ask_* 결과 artifact)만 run["messages"] 에 모아 턴에 저장한다.
    """
    from llm.v2.agent.chain import get_graph
    from llm.service import langfuse_tracing
    handler, lf_config = langfuse_tracing.callback_config(session)
    stream_kwargs = {"stream_mode": ["messages", "updates"], "subgraphs": True}
    if lf_config:
        stream_kwargs["config"] = lf_config
    stream = get_graph().stream(graph_input, **stream_kwargs)
    parents, titles, summaries = {}, {}, {}  # namespace 첫 칸 → parent tool_call_id / tool_call_id → 하위 Agent title
    new_course, course_failed = False, False
    streamed = False  # 마지막 메인 도구 호출 뒤 메인 텍스트를 흘렸는지
    sources = []  # Only provenance returned with context accepted by the main agent.
    jev_decision = None
    from llm.v2.agent.sub_agents import image_originals, redact_originals, ImageOutputStream
    originals, output_streams = image_originals(graph_input.get("messages", [])), {}
    try:
        with closing(stream):
            for ns, mode, data in stream:
                parent = parents.get(ns[0]) if ns else None
                if mode == "messages":
                    chunk, meta = data
                    if ns and meta.get("parent_id"):
                        parents[ns[0]] = parent = meta["parent_id"]
                    if meta.get("langgraph_node") != "model" or not isinstance(chunk, AIMessage) or not chunk.text:
                        continue
                    if ns and not parent:
                        continue  # 출처를 모르는 하위 텍스트는 메인 답에 섞지 않는다
                    if not ns:
                        streamed = True
                    key = (ns, meta.get("langgraph_step"), meta.get("langgraph_node"), chunk.id)
                    guard = output_streams.setdefault(key, (ImageOutputStream(originals), parent))[0]
                    text = guard.feed(chunk.text)
                    if text:
                        yield PublicChatEvent.DELTA.value, {"text": text, **({"parent_id": parent} if ns else {})}
                    continue
                for key in [key for key in output_streams if key[0] == ns]:
                    guard, stream_parent = output_streams.pop(key)
                    text = guard.feed("", final=True)
                    if text:
                        yield PublicChatEvent.DELTA.value, {"text": text, **({"parent_id": stream_parent} if ns else {})}
                for update in data.values():
                    if isinstance(update, dict) and "attachment_messages" in update:
                        originals = sorted(set(originals) | set(image_originals((update["attachment_messages"] or {}).values())), key=len, reverse=True)
                    if not ns and isinstance(update, dict) and "attachment_sources" in update:
                        sources = update["attachment_sources"] or []
                    if not ns and isinstance(update, dict) and update.get("decision"):
                        jev_decision = update["decision"]
                    if not ns and isinstance(update, dict) and (update.get("decision") or {}).get("course_request") == "NEW":
                        new_course = True
                    for message in (update or {}).get("messages") or [] if isinstance(update, dict) else ():
                        if originals:
                            message = type(message).model_validate(redact_originals(message.model_dump(), originals))
                        if ns and isinstance(message, AIMessage) and message.response_metadata.get("parent_id"):
                            parents[ns[0]] = parent = message.response_metadata["parent_id"]
                        if not ns and isinstance(message, AIMessage) and not message.tool_calls:
                            citations = redact_originals(_citation_links(message, sources), originals)
                            run["answer"] = str(message.text) + citations
                            if not streamed:
                                yield PublicChatEvent.DELTA.value, {"text": run["answer"]}  # 청크 없이 끝난 답: 한 번에
                            elif citations:
                                yield PublicChatEvent.DELTA.value, {"text": citations}
                        elif isinstance(message, AIMessage) and message.tool_calls:
                            if not ns:
                                run["messages"].append(message)
                                streamed = False
                            for call in message.tool_calls:
                                titles[call["id"]] = tool_title(call["name"], call.get("args"))
                                summaries[call["id"]] = tool_summary(call["name"], call.get("args"))
                                yield PublicChatEvent.TOOL.value, _public_tool(
                                    call["id"], call["name"], PublicToolStatus.RUNNING.value, parent, titles[call["id"]],
                                    summaries[call["id"]])
                        elif isinstance(message, ToolMessage):
                            if message.status == "error" and (message.name == "plan_course" or
                                    (message.name == "ask_course" and isinstance(message.artifact, list))):
                                course_failed = True
                            if not ns:
                                run["messages"].append(message)
                                if message.name == "present_planning_questions" and message.status != "error":
                                    payload = public_ui(message.artifact)
                                    if payload:
                                        yield "planning", payload
                            status = PublicToolStatus.FAILED if message.status == "error" else PublicToolStatus.COMPLETED
                            yield PublicChatEvent.TOOL.value, _public_tool(
                                message.tool_call_id, message.name, status.value, parent, titles.get(message.tool_call_id),
                                summaries.get(message.tool_call_id))
        for guard, stream_parent in output_streams.values():
            text = guard.feed("", final=True)
            if text:
                yield PublicChatEvent.DELTA.value, {"text": text, **({"parent_id": stream_parent} if stream_parent else {})}
        if new_course and not course_failed:
            run["course_history_reset"] = True
        tid = getattr(handler, "last_trace_id", None) if handler is not None else None
        if isinstance(tid, str) and tid:
            run["trace_id"] = tid
    finally:
        # 실패/취소여도 이미 받은 JEV 판정은 남긴다. 키 없으면 handler가 없어 no-op.
        tid = getattr(handler, "last_trace_id", None) if handler is not None else None
        if isinstance(tid, str) and tid:
            langfuse_tracing.record_jev(handler, jev_decision)


def _stream_turn(thread, prefix, turns, human, context, charge, session=None):
    """프레임: tool*/delta* → done | stopped | error (chat_runs.stream_turn). 저장 답변 = 마지막 도구 없는 model 호출의 답."""
    run = {"answer": "", "messages": []}
    from llm.v2.middleware.attachment_context import recent_messages
    from llm.v2.course.conversation_scope import scoped_messages
    scoped = scoped_messages(prefix, turns)
    graph_input = {"messages": recent_messages([*_model_history(scoped, turns), human]), "attachment_session_id": thread.thread_id,
                   "tool_group_ids": human.additional_kwargs.get("tool_group_ids", [])}
    from llm.v2.course.memory import restore
    graph_input["course_memory"] = restore(scoped, turns)
    if context:
        graph_input["context"] = context
    return chat_runs.stream_turn(thread, prefix, turns, human, lambda: _frames(graph_input, run, session), run,
                                 label="v2", charge=charge)


def _start(session, thread, begin, context):
    """예약(부족하면 InsufficientCredits) → 질문 저장 → 스트림. 저장 실패면 예약을 0 으로 푼다."""
    charge = usage.reserve(session)
    try:
        frames = _stream_turn(thread, *begin(), context, charge, session)
        next(frames)  # priming
    except BaseException:
        usage.settle(charge)
        raise
    return frames


def send_message(session, content, context=None, input_options=None):
    """V2 사용자 메시지를 저장하고 (event, data) 튜플을 흘려보내는 제너레이터를 돌려준다."""
    thread = ChatThread(session.id)
    return _start(session, thread, lambda: thread.ask(content, input_options), context)


def message_update(session, message_id, content, context=None, input_options=None):
    """V2: 해당 사용자 메시지 뒤를 지우고 같은 ID 로 질문을 바꾼 뒤 다시 답한다."""
    thread = ChatThread(session.id)
    return _start(session, thread, lambda: thread.edit(message_id, content, input_options), context)
