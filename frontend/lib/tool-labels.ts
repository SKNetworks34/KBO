// 채팅 진행 표시와 LLMOps 관리자가 같이 쓰는 한국어 이름.
// serializer/message.py 가 넘겨주는 tool_name 은 LangChain 도구 함수 이름이라 화면에 그대로 쓰기 어렵다.
export const TOOL_LABELS: Record<string, string> = {
  search_places: "장소 검색",
  search_courses: "코스 검색",
  get_course: "코스 조회",
  get_directions: "경로 검색",
  search_tourism: "관광지 검색",
  get_weather: "날씨 조회",
  search_community_posts: "커뮤니티 검색",
  get_prediction_games: "승부예측 조회",
  get_stadium: "구장 정보 조회",
  get_seat_zones: "좌석 구역 조회",
  get_seat_views: "좌석 시야 조회",
  get_ticket_prices: "티켓 가격 조회",
  get_ticket_policies: "예매 정책 조회",
  get_transport: "교통 정보 조회",
  get_food_stores: "매점 정보 조회",
  get_facilities: "편의시설 조회",
  get_stadium_contents: "구장 콘텐츠 조회",
  get_seat_maps: "좌석도 조회",
  get_baseball_schema: "야구 데이터 스키마 조회",
  execute_baseball_select: "야구 기록 조회",
  search_documents_tool: "규칙·안내 문서 검색",
  ask_baseball: "야구 정보 확인",
  ask_travel_research: "여행 정보 조사",
  ask_web_research: "웹 정보 조사",
  jev_browse: "웹 근거 확인",
  jev_read_body: "웹 원문 확인",
  ask_place_data: "장소 정보 확인",
  ask_course: "코스 생성·수정",
  plan_course: "코스 검증",
  get_games: "경기 일정 조회",
  get_stadiums: "구장 목록 조회",
  get_standings: "순위 조회",
  search_kbo_documents: "구장 안내 문서 검색",
  get_ticket_policy: "구장별 예매 정책 조회",
  search_players: "선수 검색",
  search_nearby_places: "구장 주변 장소 검색",
  search_place_knowledge: "장소 자료 검색",
  search_highlight_rag: "하이라이트 의미 검색",
  search_highlight_scenes: "하이라이트 조건 검색",
  select_highlight_scenes: "하이라이트 장면 선택",
  ask_highlight: "하이라이트 확인",
  present_planning_questions: "확인 질문",
  inspect_highlight_candidate: "하이라이트 후보 확인",
  review_highlight_candidate: "하이라이트 후보 판정",
};

// 아래는 관리자 화면용이다. 모르는 이름은 원래 이름을 그대로 보여 준다.
const CAPABILITY_LABELS: Record<string, string> = {
  web_research: "웹 페이지 확인", schedule: "경기 일정", standings: "순위·구단 기록", players: "선수 정보",
  highlight: "하이라이트 영상", baseball_stats: "기록 통계", rules: "야구 규칙", stadium_info: "구장 정보",
  carry_in: "반입 물품", parking_transport: "주차·교통", community: "커뮤니티·예측", nearby_places: "주변 맛집·카페",
  tourism: "관광·숙박", directions: "길찾기", courses: "공개 코스 찾기", weather: "날씨", day_plan: "직관 코스 짜기",
  "(없음)": "분류 없음",
};
const NODE_NAMES: Record<string, string> = {
  LangGraph: "전체 흐름", model: "모델 단계", tools: "도구 실행", jev_decision: "답변 여부 판정", TypeSafeClassifier: "분류 모델",
  "place_rag.search": "장소 자료 검색", "highlight.search_scenes": "하이라이트 조건 검색", "highlight.search_rag": "하이라이트 의미 검색",
  "knowledge.retrieve_venue": "구장 자료 검색", "knowledge.search_kbo_rows": "KBO 문서 검색", "club.retrieval.search": "구단 자료 검색",
};
const TYPE_LABELS: Record<string, string> = { CHAIN: "단계", SPAN: "단계", AGENT: "에이전트", GENERATION: "모델 호출", TOOL: "도구", EVENT: "기록", RETRIEVER: "검색" };
const LEVEL_LABELS: Record<string, string> = { DEFAULT: "정상", WARNING: "경고", ERROR: "오류" };
const RULE_LABELS: Record<string, string> = { thumbs_down: "아쉬워요", jev_reject: "답변 거절", error: "오류", slow: "느린 응답", jev_pick: "JEV 선별" };
// jev_pick 이 저장하는 고른 이유(llm/service/llmops_jev_pick.py CRITERIA).
const JEV_REASON_LABELS: Record<string, string> = { missing_info: "답에서 빠진 내용", missing_capability: "필요한 기능 미선택", unanswered: "답하지 못함" };

export const VERDICT = { correct: "맞음", incorrect: "틀림", unsafe: "위험" } as const;
// 에이전트 → 그 에이전트의 프롬프트. 관리자 화면에서는 어디서나 프롬프트 목록과 같은 에이전트 이름을 쓴다.
export const AGENT_PROMPTS: Record<string, string> = {
  supervisor: "kbo/main", ask_baseball: "kbo/baseball", ask_travel_research: "kbo/travel", ask_web_research: "kbo/web",
  ask_place_data: "kbo/place", ask_highlight: "kbo/highlight", ask_course: "kbo/course",
};
// 서버는 상위 실행을 찾지 못한 모델 호출을 unknown 에이전트로 준다.
const agentName = (name: string): string | undefined => name === "unknown" ? "알 수 없음" : PROMPT_LABELS[AGENT_PROMPTS[name]]?.agent;
export const toolLabel = (name: string) => agentName(name) ?? TOOL_LABELS[name] ?? name;
export const capabilityLabel = (name: string) => CAPABILITY_LABELS[name] ?? name;
export const typeLabel = (type: string) => TYPE_LABELS[type.toUpperCase()] ?? type;
export const levelLabel = (level: string) => LEVEL_LABELS[level] ?? level;
export const ruleLabel = (name: string) => RULE_LABELS[name] ?? name;
export const jevReasonLabel = (name: string) => JEV_REASON_LABELS[name] ?? name;

// 프롬프트 이름 → 어느 에이전트의 무슨 프롬프트인지. 적힌 순서(총괄 → 공통 → 나머지)가 목록의 묶음 순서다.
export const PROMPT_LABELS: Record<string, { agent: string; title: string }> = {
  "kbo/main": { agent: "총괄 에이전트", title: "기본 역할" },
  "kbo/persona": { agent: "공통", title: "성격" },
  "kbo/content-rules": { agent: "공통", title: "내용 규칙" },
  "kbo/grounding-rules": { agent: "공통", title: "근거 규칙" },
  "kbo/tone-rules": { agent: "공통", title: "말투 규칙" },
  "kbo/attachment-evidence": { agent: "공통", title: "첨부 자료 읽기" },
  "kbo/agent": { agent: "공통", title: "기본" },
  "kbo/baseball": { agent: "야구 정보 에이전트", title: "기본 역할" },
  "kbo/travel": { agent: "여행 정보 에이전트", title: "기본 역할" },
  "kbo/web": { agent: "웹 정보 에이전트", title: "기본 역할" },
  "kbo/place": { agent: "장소 정보 에이전트", title: "기본 역할" },
  "kbo/highlight": { agent: "하이라이트 에이전트", title: "기본 역할" },
  "kbo/course": { agent: "코스 에이전트", title: "기본 역할" },
  "kbo/course-creation": { agent: "코스 에이전트", title: "새 코스 요청 해석" },
  "kbo/course-editing": { agent: "코스 에이전트", title: "코스 수정 요청 해석" },
  "kbo/course-edit-choice": { agent: "코스 에이전트", title: "교체할 장소 고르기" },
  "kbo/course-public": { agent: "코스 에이전트", title: "공개 코스 조회" },
  "kbo/course-evidence-memory": { agent: "코스 에이전트", title: "장소 조건 나누기" },
  "kbo/course-grounding": { agent: "코스 에이전트", title: "인용 근거 확인" },
  "kbo/course-profile-features": { agent: "코스 에이전트", title: "후기에서 특징 찾기" },
  "kbo/course-quality-research": { agent: "코스 에이전트", title: "매장 실내 상태 판정" },
  "kbo/lodging-requirements": { agent: "숙소 검색", title: "숙박 조건 나누기" },
  "kbo/lodging-pages": { agent: "숙소 검색", title: "숙소 페이지 확인" },
  "kbo/nearby": { agent: "주변 장소 에이전트", title: "주변 장소 안내" },
  "kbo/venue": { agent: "구장 정보 에이전트", title: "구장 안내" },
  "kbo/club": { agent: "구단 에이전트", title: "기본 역할" },
  "kbo/club-community": { agent: "구단 에이전트", title: "커뮤니티·승부예측 조회" },
};
export const promptLabel = (name: string) => {
  const prompt = PROMPT_LABELS[name];
  return prompt ? `${prompt.agent} · ${prompt.title}` : name;
};
// Langfuse 라벨의 화면 이름. API 값은 그대로 보낸다.
export const RELEASE_LABELS: Record<string, string> = { production: "사용 중", staging: "시험용", latest: "최신" };
export const releaseLabel = (label: string) => RELEASE_LABELS[label] ?? label;

// 추적 노드 이름. 번역이 무의미한 미들웨어는 "내부 단계"로 묶는다.
export function nodeLabel(name: string | null | undefined, type: string | null = "") {
  const label = name ? agentName(name) ?? TOOL_LABELS[name] ?? NODE_NAMES[name] : undefined;
  if (label) return label;
  if (name?.includes("Middleware")) return "내부 단계";
  return (type || "").toUpperCase() === "GENERATION" ? "모델 호출" : name || "이름 없음";
}
