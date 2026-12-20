"""Document retrieval shared by answer agents."""
import contextvars
import functools
import json
import os
import re
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import StructuredTool, ToolException, tool
from django.conf import settings
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

NO_DOCUMENTS_MESSAGE = "관련 문서를 찾을 수 없습니다."

TOP_K = int(os.getenv("VENUE_TOP_K", "10"))
MAX_DISTANCE = float(os.getenv("VENUE_MAX_DISTANCE", "0.5"))
VENUE_CATEGORIES = ["FOOD_IN", "FOOD_OUT", "CAFE", "SPOT", "FACILITY", "CONTENT", "TRANSPORT", "STADIUM", "OPERATION"]

def grade(meta: dict) -> str:
    ev = str(meta.get("evidence_type") or "").upper()
    st = str(meta.get("status") or "").upper()
    if ev == "UNOFFICIAL":
        return "UNOFFICIAL"
    if ev == "THIRD_PARTY_API":
        return "THIRD_PARTY"
    if st in {"CONFIRMED", "CONFIRMED_OFFICIAL", "CONFIRMED_BASELINE"} or (not st and ev in {"", "OFFICIAL", "DERIVED"}):
        return "OFFICIAL"
    return "UNCERTAIN"

def _metadata_dict(metadata) -> dict:
    """DB driver가 반환한 metadata를 항상 dict로 정규화한다."""
    if isinstance(metadata, dict):
        return metadata
    if isinstance(metadata, str):
        try:
            value = json.loads(metadata)
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}

def vector_search(query: str, stadium: str | None, categories: list[str] | None,
                  in_stadium_flag: str | None = None, qvec: list[float] | None = None) -> list[dict]:
    """구장·카테고리·안팎 조건을 적용한 벡터 검색. qvec 을 주면 임베딩을 다시 하지 않는다(평가용)."""
    if qvec is None:
        from llm.v2.club.retrieval import embed
        qvec = embed(query)
    from llm import vector_store
    rows = [(doc["content"], doc["metadata"], doc["dist"]) for doc in vector_store.search(
        qvec, k=TOP_K, stadium=stadium, categories=categories or VENUE_CATEGORIES, flag=in_stadium_flag)]
    out = []
    for content, meta, dist in rows:
        if float(dist) > MAX_DISTANCE:
            continue
        meta = _metadata_dict(meta)
        out.append({"content": content, "metadata": {**meta, "distance": float(dist), "match_type": "vector"}})
    return out

def _keyword_patterns(query: str) -> list[str]:
    tokens = re.findall(r"[가-힣A-Za-z0-9]+", query)
    aliases = {"포토존": "PHOTOZONE", "사진": "PHOTOZONE", "교통": "TRANSPORT", "대중교통": "TRANSPORT"}
    tokens.extend(aliases[t] for t in tokens if t in aliases)
    return [f"%{t}%" for t in dict.fromkeys(tokens) if len(t) >= 2]

def keyword_fallback_search(query: str, stadium: str | None, categories: list[str] | None,
                            in_stadium_flag: str | None, top_k: int) -> list[dict]:
    """벡터가 부족할 때 content/metadata 를 ILIKE 로 보조 검색 (test.py keyword_fallback_search)"""
    patterns = _keyword_patterns(query)
    if not patterns:
        return []
    from llm import vector_store
    import heapq

    def score(row):
        text = f"{row[0]} {json.dumps(row[1] or {}, ensure_ascii=False)}".lower()
        return sum(p.strip("%").lower() in text for p in patterns)

    # ponytail: bounded-memory corpus scan; use an indexed text field if latency grows.
    candidates = ((doc["content"], doc["metadata"]) for doc in vector_store.iter_documents(
        stadium, categories or VENUE_CATEGORIES, in_stadium_flag))
    rows = heapq.nlargest(top_k, (row for row in candidates if score(row)), key=score)
    return [{"content": c, "metadata": {**_metadata_dict(m), "distance": None, "match_type": "keyword_fallback"}}
            for c, m in rows]

def _venue_doc_id(doc):
    meta = doc.get("metadata") or {}
    return meta.get("doc_id") or doc.get("content")


def hybrid_venue_search(query: str, docs: list[dict], stadium, categories, flag) -> list[dict] | None:
    """구장 안팎 문서: 벡터 결과(거리 필터 통과분)와 키워드(BM25) 상위 TOP_K 를 RRF 로 합친다. 키워드 결과가 없으면 None."""
    from llm import sparse_index
    try:
        sparse = sparse_index.search(query, k=TOP_K, stadium=stadium, categories=categories or VENUE_CATEGORIES, flag=flag)
    except Exception:  # noqa: BLE001 - 키워드 색인 장애는 벡터 검색으로 대신한다
        sparse = None
    if not sparse:
        return None
    keyword_docs = [{"content": d.get("content") or "", "metadata": {**_metadata_dict(d.get("metadata")), "distance": None,
                                                                   "match_type": "keyword"}} for d in sparse]
    fused = sparse_index.rrf(docs, keyword_docs, key=_venue_doc_id)
    return [{"content": d["content"], "metadata": {**d["metadata"], "rrf": d["rrf"]}} for d in fused]


def retrieve_venue(query: str, slots: dict, mode: str | None = None, original: str | None = None,
                   qvec: list[float] | None = None) -> tuple[list[dict], str]:
    """검색어 변환 뒤 단계: 벡터(+키워드 RRF) → 결과가 3개 미만이면 키워드 부분일치 fallback. 반환 (문서, 방법)."""
    from llm.service import langfuse_tracing
    return langfuse_tracing.trace_search(
        "knowledge.retrieve_venue", query,
        lambda: _retrieve_venue(query, slots, mode, original, qvec),
        lambda result: langfuse_tracing.preview_hits(result[0]),
    )


def _retrieve_venue(query: str, slots: dict, mode: str | None = None, original: str | None = None,
                    qvec: list[float] | None = None) -> tuple[list[dict], str]:
    stadium, cats, flag = slots.get("stadium_code"), slots.get("categories"), slots.get("in_stadium_flag")
    docs = vector_search(query, stadium, cats, flag, qvec)
    method = "vector" if docs else "none"
    if (mode or search_mode(venue=True)) != "vector":
        fused = hybrid_venue_search(query, docs, stadium, cats, flag)
        if fused:
            docs, method = fused, "hybrid"
    fetch_k = max(TOP_K * 2, 10)
    if not docs or len(docs) < 3:
        # 내부/외부가 명시된 경우 fallback에서도 그 조건을 풀지 않는다.
        fb = keyword_fallback_search(query, stadium, cats, flag, fetch_k)
        if not fb and original and original != query:
            fb = keyword_fallback_search(original, stadium, cats, flag, fetch_k)
        if fb:
            docs, method = fb, "keyword_fallback"
    return docs[:fetch_k], method


def search_documents(query: str, slots: dict) -> dict:
    """검색어 변환 → 벡터 검색(+키워드 RRF) → 소프트 필터 → 키워드 fallback (test.py search_documents)"""
    transformed = transform_query(query)
    slots = {**infer_slots(f"{query} {transformed}"), **{k: v for k, v in slots.items() if v}}
    docs, method = retrieve_venue(transformed, slots, original=query)
    return {"original_query": query, "transformed_query": transformed, "documents": docs, "search_method": method}

def format_documents(docs: list[dict]) -> str:
    if not docs:
        return NO_DOCUMENTS_MESSAGE
    return "\n\n".join(
        f"[문서 {i}] (등급={grade(d['metadata'])} · 구장={d['metadata'].get('stadium_code')} · 카테고리={d['metadata'].get('category')})\n{d['content']}"
        for i, d in enumerate(docs, 1)
    )

CATEGORIES = {'OPERATION', 'CAFE', 'FOOD_IN', 'FOOD_OUT', 'TRANSPORT', 'STADIUM', 'PRICE', 'SEAT', 'TICKET_POLICY', 'FACILITY', 'CONTENT', 'CARRY_IN', 'REENTRY', 'RULE', 'SPOT'}
DOC_K = 5

SEARCH_MODES = ("vector", "hybrid", "hybrid_rerank", "hybrid_score", "rerank", "vector_rerank")


def search_mode(venue=False):
    """검색 방식. 기본값은 골든셋 측정(10/12)으로 정했다.
    - RAG_SEARCH_MODE (규정·구장 문서, search_kbo_documents) 기본 rerank: 벡터+BM25 가중 RRF 후보 30개 → voyage rerank-2.5.
      규정 31문항 Hit@1 0.710→0.903, Hit@5 0.968→1.000 / 구장 23문항 Hit@1 0.783→0.826 (RRF 만으로는 규정이 나빠졌다)
    - RAG_VENUE_SEARCH_MODE (구장 안팎 장소, search_documents_tool) 기본 hybrid: venue 23문항 Hit@1 0.783→0.826, 42→27ms
    값: vector(벡터 상위 50 + 키워드 재정렬) · hybrid(벡터·BM25 가중 RRF) · hybrid_rerank(RRF + 규칙 리랭크)
        · hybrid_score(키워드로 후보 확장 + 벡터 유사도 + 키워드 재정렬 + 키워드 점수×RAG_SPARSE_WEIGHT)
        · rerank(가중 RRF 상위 후보 → 모델 리랭커, llm.reranker) · vector_rerank(벡터 상위 후보 → 모델 리랭커)"""
    name, default = ("RAG_VENUE_SEARCH_MODE", "hybrid") if venue else ("RAG_SEARCH_MODE", "rerank")
    mode = os.getenv(name, default).strip().lower()
    return mode if mode in SEARCH_MODES else default


def hybrid_kbo_rows(query, vec, candidate_k, stadium, cats, k, mode=None) -> list[dict]:
    """벡터 상위 candidate_k 와 키워드(BM25, llm.sparse_index) 상위 candidate_k 를 RRF 로 합친다.
    sparse 색인이 없거나 키워드 결과가 비면 이전 방식(벡터 + 키워드 재정렬)으로 돌아간다."""
    from llm.v2.club.retrieval import keyword_rerank, keywords, search
    mode = mode or search_mode()
    dense = search(vec, k=candidate_k, stadium=stadium, categories=cats)[0]
    if mode == "vector":
        return keyword_rerank(query, dense, k=k)
    vector_order = keyword_rerank(query, dense, k=len(dense))  # 이전 방식 순서: 리랭커 실패 시 대체
    if mode == "vector_rerank":
        return model_rerank(query, vector_order, k, fallback=vector_order)
    from llm import sparse_index, vector_store
    try:
        sparse = sparse_index.search(query, k=candidate_k, stadium=stadium, categories=cats)
    except Exception:  # noqa: BLE001 - 키워드 색인 장애는 벡터 검색으로 대신한다
        sparse = None
    if not sparse:
        return model_rerank(query, vector_order, k, fallback=vector_order) if mode == "rerank" else vector_order[:k]
    if mode == "hybrid_score":
        return score_fusion(query, vec, dense, sparse, k)
    fused = sparse_index.rrf(dense, [vector_store.legacy_row(doc) for doc in sparse],
                             weights=[1.0, sparse_index.SPARSE_RRF_WEIGHT])
    if mode == "hybrid_rerank":
        fused = rule_rerank(query, fused)
    if mode == "rerank":
        return model_rerank(query, fused, k, fallback=vector_order)
    return fused[:k]


def model_rerank(query, rows, k, fallback=None) -> list[dict]:
    """후보 상위 RAG_RERANK_CANDIDATES 개를 모델 리랭커로 다시 줄 세운다.
    리랭커가 실패하면 fallback(이전 방식 순서: 벡터 + 키워드 재정렬)을 쓴다. RRF 순서는 리랭커 없이는 규정에서 더 나빴다."""
    from llm import reranker
    pool = rows[:reranker.candidates()]
    ranked = reranker.rerank(query, pool, k)
    if not ranked:
        return (fallback or pool)[:k]
    ranked = ranked[:k]
    anchor = (fallback or [None])[0]  # 안전장치: 이전 방식 1위 문서는 최종 k 개 안에 남긴다
    if anchor and anchor.get("doc_id") not in {r.get("doc_id") for r in ranked} and len(ranked) == k:
        ranked[-1] = anchor  # 리랭커가 단어 겹침(예: '주차 요금' → 티켓 요금 문서)에 쏠려도 원래 1위를 잃지 않는다
    return ranked


EXACT_BONUS, KEYWORD_BONUS, AUTHORITY_BONUS = 0.020, 0.010, 0.005


def rule_rerank(query, rows):
    """규칙 기반 리랭크(모델 없음): rrf + 0.020×제목 정확 일치 + 0.010×본문 키워드 비율 + 0.005×공식 문서.
    제목은 청크 첫 줄('[KBO 리그규정 2026] 제5장 … > 제34조 준플레이오프')이라 쌍둥이 조항(준PO·PO)을 가른다."""
    from llm.v2.club.retrieval import keywords
    toks = [t.upper() for t in keywords(query)]

    def score(row):
        content = (row.get("content") or "").upper()
        title = content.split("\n", 1)[0]
        exact = any(re.search(rf"(?<![가-힣A-Z0-9]){re.escape(t)}(?![가-힣A-Z0-9])", title) for t in toks) if toks else False
        keyword = sum(t in content for t in toks) / len(toks) if toks else 0.0
        official = _kbo_grade(row) == "OFFICIAL"
        return row["rrf"] + EXACT_BONUS * exact + KEYWORD_BONUS * keyword + AUTHORITY_BONUS * official

    return sorted(rows, key=score, reverse=True)


def score_fusion(query, vec, dense, sparse, k, weight=None) -> list[dict]:
    """후보 = 벡터 상위 ∪ 키워드 상위. 키워드로만 들어온 후보도 벡터 거리를 구해, 이전 방식(벡터 유사도 + 키워드 재정렬)에
    키워드(BM25) 점수를 최고점 대비 0~1 로 맞춰 weight 만큼 더한다. 벡터가 놓친 후보를 살리면서 벡터 순위는 크게 흔들지 않는다."""
    from llm.v2.club.retrieval import keywords
    from llm import sparse_index, vector_store
    weight = sparse_index.SPARSE_WEIGHT if weight is None else weight
    have = {row.get("doc_id") for row in dense}
    extra = [doc for doc in sparse if vector_store.legacy_row(doc).get("doc_id") not in have]
    distances = sparse_index.dense_distances(vec, [doc["point_id"] for doc in extra]) if extra else {}
    rows = list(dense) + [{**vector_store.legacy_row(doc), "dist": distances[doc["point_id"]]}
                          for doc in extra if doc["point_id"] in distances]
    top = max((doc["sparse_score"] for doc in sparse), default=0.0) or 1.0
    sparse_by_id = {vector_store.legacy_row(doc).get("doc_id"): doc["sparse_score"] / top for doc in sparse}
    toks = [t.upper() for t in keywords(query)]

    def score(row):
        body = (row.get("content") or "").upper()
        keyword = 0.3 * sum(t in body for t in toks) / len(toks) if toks else 0.0  # keyword_rerank 와 같은 가산
        return (1 - row["dist"]) + keyword + weight * sparse_by_id.get(row.get("doc_id"), 0.0)

    return sorted(rows, key=score, reverse=True)[:k]


def search_kbo_rows(query, stadium=None, categories=None, k=DOC_K, _search=None, _embed=None, mode=None) -> list[dict]:
    """Qdrant 하이브리드 검색(벡터+키워드 RRF, RAG_SEARCH_MODE). 카테고리로 0건이면 카테고리를 풀고 한 번 더."""
    from llm.service import langfuse_tracing
    return langfuse_tracing.trace_search(
        "knowledge.search_kbo_rows", query,
        lambda: _search_kbo_rows(query, stadium, categories, k, _search, _embed, mode),
        langfuse_tracing.preview_hits,
    )


def _search_kbo_rows(query, stadium=None, categories=None, k=DOC_K, _search=None, _embed=None, mode=None) -> list[dict]:
    cats = [c.upper() for c in (categories or []) if c and c.upper() in CATEGORIES] or None
    if _search is None:
        from llm.v2.club.retrieval import embed
        _embed = _embed or embed
        _search = lambda v, kk, st, ct: hybrid_kbo_rows(query, v, kk, st, ct, k, mode)  # noqa: E731
    vec = _embed(query)
    candidate_k = max(50, k)  # V1과 같은 후보 폭, 최종 반환은 k
    rows = _search(vec, candidate_k, stadium, cats)
    if not rows and cats:
        rows = _search(vec, candidate_k, stadium, None)
    return list(rows)[:k]

TEAM_ALIASES: dict[str, tuple[str, str]] = {
    "SSG랜더스": ("SSG", "MUNHAK"), "인천SSG랜더스필드": ("SSG", "MUNHAK"), "SSG랜더스필드": ("SSG", "MUNHAK"),
    "랜더스필드": ("SSG", "MUNHAK"), "쓱랜더스": ("SSG", "MUNHAK"), "문학경기장": ("SSG", "MUNHAK"),
    "문학구장": ("SSG", "MUNHAK"), "인천야구장": ("SSG", "MUNHAK"), "인천구장": ("SSG", "MUNHAK"),
    "랜더스": ("SSG", "MUNHAK"), "SSG": ("SSG", "MUNHAK"), "문학": ("SSG", "MUNHAK"), "쓱": ("SSG", "MUNHAK"),
    "LG트윈스": ("LG", "JAMSIL"), "엘지트윈스": ("LG", "JAMSIL"), "트윈스": ("LG", "JAMSIL"),
    "LG": ("LG", "JAMSIL"), "엘지": ("LG", "JAMSIL"),
    "두산베어스": ("DOOSAN", "JAMSIL"), "베어스": ("DOOSAN", "JAMSIL"), "두산": ("DOOSAN", "JAMSIL"),
    "잠실야구장": ("LG", "JAMSIL"), "잠실구장": ("LG", "JAMSIL"), "잠실": ("LG", "JAMSIL"),
    "KIA타이거즈": ("KIA", "GWANGJU"), "기아타이거즈": ("KIA", "GWANGJU"), "챔피언스필드": ("KIA", "GWANGJU"),
    "광주야구장": ("KIA", "GWANGJU"), "광주구장": ("KIA", "GWANGJU"), "무등구장": ("KIA", "GWANGJU"),
    "타이거즈": ("KIA", "GWANGJU"), "챔필": ("KIA", "GWANGJU"), "KIA": ("KIA", "GWANGJU"), "기아": ("KIA", "GWANGJU"),
    "삼성라이온즈": ("SAMSUNG", "DAEGU"), "라이온즈파크": ("SAMSUNG", "DAEGU"), "대구야구장": ("SAMSUNG", "DAEGU"),
    "대구구장": ("SAMSUNG", "DAEGU"), "라이온즈": ("SAMSUNG", "DAEGU"), "삼성": ("SAMSUNG", "DAEGU"), "라팍": ("SAMSUNG", "DAEGU"),
    "롯데자이언츠": ("LOTTE", "SAJIK"), "사직야구장": ("LOTTE", "SAJIK"), "사직구장": ("LOTTE", "SAJIK"),
    "부산야구장": ("LOTTE", "SAJIK"), "부산구장": ("LOTTE", "SAJIK"), "자이언츠": ("LOTTE", "SAJIK"),
    "롯데": ("LOTTE", "SAJIK"), "사직": ("LOTTE", "SAJIK"),
    "한화이글스": ("HANWHA", "DAEJEON"), "한화생명볼파크": ("HANWHA", "DAEJEON"), "이글스파크": ("HANWHA", "DAEJEON"),
    "대전야구장": ("HANWHA", "DAEJEON"), "대전구장": ("HANWHA", "DAEJEON"), "이글스": ("HANWHA", "DAEJEON"), "한화": ("HANWHA", "DAEJEON"),
    "케이티위즈": ("KT", "SUWON"), "KT위즈": ("KT", "SUWON"), "수원야구장": ("KT", "SUWON"),
    "수원구장": ("KT", "SUWON"), "위즈파크": ("KT", "SUWON"), "케이티": ("KT", "SUWON"), "위즈": ("KT", "SUWON"), "KT": ("KT", "SUWON"),
    "NC다이노스": ("NC", "CHANGWON"), "엔씨다이노스": ("NC", "CHANGWON"), "창원야구장": ("NC", "CHANGWON"),
    "창원구장": ("NC", "CHANGWON"), "마산구장": ("NC", "CHANGWON"), "다이노스": ("NC", "CHANGWON"),
    "엔씨파크": ("NC", "CHANGWON"), "NC파크": ("NC", "CHANGWON"), "엔씨": ("NC", "CHANGWON"), "엔팍": ("NC", "CHANGWON"), "NC": ("NC", "CHANGWON"),
    "키움히어로즈": ("KIWOOM", "GOCHEOK"), "고척스카이돔": ("KIWOOM", "GOCHEOK"), "히어로즈": ("KIWOOM", "GOCHEOK"),
    "고척돔": ("KIWOOM", "GOCHEOK"), "서울돔": ("KIWOOM", "GOCHEOK"), "키움": ("KIWOOM", "GOCHEOK"), "고척": ("KIWOOM", "GOCHEOK"),
}

_ALIASES_LONGEST_FIRST = sorted(TEAM_ALIASES, key=len, reverse=True)   # "잠실야구장" 이 "잠실" 보다 먼저

CATEGORY_RULES = [
    (("교통", "대중교통", "버스", "지하철", "주차", "주차장", "오는길", "가는 법"), ["TRANSPORT"]),
    (("포토존", "포토", "사진", "포토부스", "최정존", "기념존", "전시"), ["CONTENT", "FACILITY", "SPOT"]),
    (("수유실", "수유", "유모차", "의무실", "의무", "물품보관소", "보관소", "짐보관", "화장실", "휠체어", "충전소", "편의시설", "흡연"), ["FACILITY", "STADIUM", "CONTENT"]),
    (("카페", "커피", "음료", "디저트"), ["CAFE", "FOOD_IN", "FOOD_OUT"]),
]

OUTSIDE_WORDS = ("근처", "주변", "외부", "밖")

INSIDE_WORDS = ("내부", "구장 안", "구장안", "안에서", "안에", "1루", "3루", "내야", "외야")

FOOD_WORDS = ("먹거리", "음식점", "식당", "매장", "치킨", "피자", "버거", "스낵", "맛집", "밥", "떡볶이", "만두")

def infer_slots(question: str) -> dict:
    """구장·팀·카테고리·안/밖 추론"""
    slots: dict = {}
    compact = question.replace(" ", "")
    for alias in _ALIASES_LONGEST_FIRST:
        if alias.upper() in compact.upper():
            slots["team_code"], slots["stadium_code"] = TEAM_ALIASES[alias]
            break
    for terms, cats in CATEGORY_RULES:
        if any(t in question for t in terms):
            slots["categories"] = cats
            break
    else:
        if any(t in question for t in OUTSIDE_WORDS) and any(t in question for t in FOOD_WORDS):
            slots["categories"] = ["FOOD_OUT", "CAFE"]
        elif any(t in question for t in FOOD_WORDS):
            # 내부 먹거리 질문에 외부 매장과 카페가 섞이지 않도록 원본 규칙을 유지한다.
            slots["categories"] = ["FOOD_IN", "CONTENT", "FACILITY"]
    if any(t in question for t in OUTSIDE_WORDS):
        slots["in_stadium_flag"] = "N"
    elif any(t in question for t in INSIDE_WORDS):
        slots["in_stadium_flag"] = "Y"
    return slots

_transformer = None

def transform_query(query: str) -> str:
    """검색어만 변환하며 답변 도구 루프를 시작하지 않는다."""
    global _transformer
    if _transformer is None:
        from llm.v2.venue.prompts import QUERY_TRANSFORM
        prompt = ChatPromptTemplate.from_messages([("system", QUERY_TRANSFORM), ("human", "{query}")])
        model = ChatOpenAI(model=os.getenv("LLM_MODEL") or "gpt-6-luna", timeout=25, max_retries=0, reasoning_effort="medium", use_responses_api=True,
                          max_tokens=settings.USAGE_MAX_CALL_OUTPUT_TOKENS)
        _transformer = prompt | model | StrOutputParser()
    return _transformer.invoke({"query": query}).strip() or query

search_context: contextvars.ContextVar[dict] = contextvars.ContextVar("venue_search_context")

def _tool_error(function):
    """예외가 SIMPLE 턴 전체를 깨지 않도록 status=error ToolMessage로 바꾼다."""
    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ToolException:
            raise
        except Exception as exc:
            raise ToolException(f"[조회 실패] 문서 검색 중 오류가 발생했습니다: {type(exc).__name__}") from None
    return wrapped

@tool
@_tool_error
def search_documents_tool(query: str) -> str:
    """구장 안팎 문서(먹거리·편의시설·교통·포토존·주변 맛집)에서 질문과 관련된 근거를 검색한다."""
    ctx = search_context.get({})
    result = search_documents(query, ctx.get("slots", {}))
    ctx["last"] = result
    return format_documents(result["documents"])

search_documents_tool.handle_tool_error = True

class SearchInput(BaseModel):
    query: str = Field(description="검색할 내용 (예: '고척 주차 요금', '보조배터리 반입')")
    stadium_code: str | None = Field(default=None, description="구장 코드나 이름. 모르면 비운다")
    categories: list[str] | None = Field(default=None, description="TRANSPORT, FOOD_IN, FOOD_OUT, CAFE, SPOT, FACILITY, SEAT, CARRY_IN, REENTRY, RULE 중에서. 모르면 비운다")

assistant_context: contextvars.ContextVar[dict] = contextvars.ContextVar("knowledge_assistant_context")
STADIUMS = {"JAMSIL", "GOCHEOK", "MUNHAK", "SUWON", "DAEJEON", "DAEGU", "GWANGJU", "SAJIK", "CHANGWON"}

def _stadium_code(value):
    code = str(value or "").strip().upper()
    if code in STADIUMS:
        return code
    from llm.v2.club.router import detect_stadium
    result = detect_stadium(str(value or ""))
    return result if result in STADIUMS else None

def _kbo_grade(row):
    ev, status = str(row.get("evidence_type") or "").upper(), str(row.get("status") or "").upper()
    if ev == "UNOFFICIAL":
        return "UNOFFICIAL"
    if ev == "THIRD_PARTY_API":
        return "THIRD_PARTY"
    return "OFFICIAL" if status in {"CONFIRMED", "CONFIRMED_OFFICIAL", "CONFIRMED_BASELINE", ""} else "UNCERTAIN"

def _format_kbo(rows):
    if not rows:
        return "검색 결과 없음"
    return "\n\n".join(f"[{i}] 등급={_kbo_grade(row)} · 구장={row.get('stadium') or '공통'} · 분류={row.get('category')}\n{row.get('content')}"
                       for i, row in enumerate(rows, 1))

def search_kbo_documents(query, stadium_code=None, categories=None, _search=None, _embed=None) -> str:
    """구장 안내 문서를 더 찾는다 (이미 받은 참고 문서에 없을 때만)."""
    state = assistant_context.get(None)
    if state is None:
        state = {"hint": None, "question": "", "history": [], "schema_seen": False,
                 "tools": [], "sources": [], "course": None}
        assistant_context.set(state)
    state["tools"].append("rag")
    code = _stadium_code(stadium_code) if stadium_code else state.get("hint")
    rows = search_kbo_rows(query, code, categories, _search=_search, _embed=_embed)
    for row in rows:
        state["sources"].append({"doc_id": row.get("doc_id"), "grade": _kbo_grade(row),
                                 "category": row.get("category"), "stadium": row.get("stadium")})
    return _format_kbo(rows)

def create_knowledge_tools():
    from .place_rag import create_place_rag_tool
    return (
        search_documents_tool,
        StructuredTool.from_function(
            _tool_error(search_kbo_documents), name="search_kbo_documents", args_schema=SearchInput,
            description=search_kbo_documents.__doc__,
            handle_validation_error="도구 인자 형식이 올바르지 않습니다. 설명을 보고 다시 부르세요.",
            handle_tool_error=True,
        ),
        create_place_rag_tool(),
    )
