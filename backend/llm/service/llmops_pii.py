"""개인정보 자동 라벨링: 규칙(이메일·전화·주민등록번호·카드·차량번호·비밀키)과 선택적 로컬 모델(LLMOPS_PII_URL).

label() 은 {"masked", "spans", "status", "model"} 을 돌려준다. spans 는 masked 안의 위치라 가린 값이 없다.
원문과 찾은 값은 로그·audit 에 남기지 않는다."""
import logging
import os
import re
from collections import Counter
from urllib.parse import urlsplit

import httpx

from baseball.models import Player, Stadium
from llm.service import langfuse_admin, langfuse_tracing

log = logging.getLogger(__name__)
TIMEOUT = 10.0  # 로컬 CPU 추론 한 번. 모델이 느린 기기면 늘린다. 글 1,000자마다 1초를 더한다.
MAX_TIMEOUT = 45.0  # 화면 요청이 nginx /api/ 기본 60초 안에 끝나야 한다.
LOW_SCORE = 0.7  # 이보다 낮은 모델 점수가 있으면 "확인 필요"
STATUS_LABELS = {"none": "없음", "masked": "가림", "check": "확인 필요"}
ROSTER_EMPTY = "선수 명단이 비어 있어 선수 이름도 가려져요"

# 모델 라벨 → 토큰에 쓰는 종류. 모르는 라벨은 비밀값으로 가린다(놓치는 것보다 낫다).
MODEL_KINDS = {
    "private_person": "이름", "personal_handle": "이름", "private_address": "주소", "account_number": "계좌번호",
    "private_phone": "전화번호", "private_email": "이메일", "private_url": "링크", "ip_address": "링크",
    "secret": "비밀값",
}
DATE_LABEL = "private_date"  # 경기 날짜와 구분되지 않아 가리지 않고 표시만 한다

# Langfuse 추적이 이미 가린 토큰과 여기서 만드는 토큰은 다시 건드리지 않는다.
PLACEHOLDERS = {"EMAIL": "이메일", "RRN": "주민등록번호", "PHONE": "전화번호"}
KINDS = ("이름", "주소", "계좌번호", "전화번호", "이메일", "주민등록번호", "카드번호", "차량번호", "링크", "비밀값")
TOKEN = re.compile(r"\[(" + "|".join((*PLACEHOLDERS, *KINDS)) + r")\]")

# 카드: 3~6·9·22~27 로 시작하는 13~19자리(4-4-4-4, 4-6-5 묶음 포함) 중 Luhn 통과. 연도 나열(19xx·20xx)은 시작 숫자에서 빠진다.
CARD = re.compile(
    r"(?<![\d-])(?=[3-69]|2[2-7])"
    r"(?:\d{4}([ -])\d{4}\1\d{4}\1\d{4}(?:\1\d{1,3})?|\d{4}([ -])\d{6}\2\d{4,5}|\d{13,19})(?![\d-])"
)
# 차량번호: 12가3456, 123가 4567, 서울12가3456. 뒤에 단위가 붙으면(101호 2024년) 번호판이 아니다.
PLATE = re.compile(
    r"(?<!\d)(?:(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주) ?)?"
    r"\d{2,3}[가나다라마거너더러머버서어저고노도로모보소오조구누두루무부수우주아바사자하허호배] ?\d{4}"
    r"(?!\d|년|월|일|원|명|개|점|승|패|무|분|초|석|회|시|km|m|%)"
)
# 모델(한국어 파인튜닝)에는 비밀값 라벨이 없어 자주 붙여 넣는 키 모양만 규칙으로 가린다.
SECRET = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{5,})"
)
# 이름을 추측하지는 않는다. 사람을 가리키는 말이 있는데 가린 이름이 없으면 사람이 본다.
PERSON_CUE = re.compile(
    r"제 이름|이름은|이름 ?:|성함|성명|친구|받는 ?(?:사람|분)|보내는 ?(?:사람|분)|수령인|예금주"
    r"|저는 ?[가-힣]{2,4}(?:이고|이에요|예요|입니다|이라고|라고)"
)
# 모델에는 건강 정보 라벨이 없다. 가리지 않고 사람이 보게만 한다.
HEALTH_CUE = re.compile("당뇨|고혈압|임신|장애|수술|복용|진단|알레르기|우울증|공황|천식|투병")
# 날짜는 가리지 않지만, 생일을 말하는 글에 날짜가 있으면 사람이 본다. 모델이 날짜를 놓쳐도 흔한 모양은 잡는다.
BIRTH_CUE = re.compile("생일|생년월일|태어")
DATE = re.compile(r"\d{1,2}\s*월\s*\d{1,2}|\d{2}\s*년|\d{2,4}[./-]\d{1,2}[./-]\d{1,2}|(?<!\d)(?:\d{6}|\d{8})(?!\d)")
RULES = (
    ("이메일", langfuse_tracing._EMAIL),
    ("주민등록번호", langfuse_tracing._RRN),
    ("전화번호", langfuse_tracing._PHONE),
    ("카드번호", CARD),
    ("차량번호", PLATE),
    ("비밀값", SECRET),
)


def _luhn(value):
    digits = [int(char) for char in value if char.isdigit()]
    return (sum(digits[-1::-2]) + sum(sum(divmod(digit * 2, 10)) for digit in digits[-2::-2])) % 10 == 0


# 구장 주소는 "서울 송파구 …"처럼 줄여 쓰는 일이 많다.
PROVINCES = {"경상남도": "경남", "경상북도": "경북", "전라남도": "전남", "전라북도": "전북", "충청남도": "충남",
             "충청북도": "충북", "전남광주통합특별시": "광주"}


def _address_forms(address):
    province, _, rest = (address or "").strip().partition(" ")
    short = PROVINCES.get(province) or re.sub("(특별자치시|특별자치도|특별시|광역시|도)$", "", province)
    return {address, rest, f"{short} {rest}", f"{short}시 {rest}"} if rest else {address}


def public_names():
    """가리지 않는 공개 이름: DB 의 선수·구장 이름과 구장 주소, 앱이 쓰는 "문학구장" 같은 별칭. 요청당 한 번 읽는다."""
    from llm.v2.club.structured import STADIUM_PLACE
    names = {*Player.objects.values_list("name", flat=True), *STADIUM_PLACE.values()}
    for name, address in Stadium.objects.values_list("stadium_name_ko", "address"):
        names.add(name)
        names.update(_address_forms(address))
    return {name.strip() for name in names if name and len(name.strip()) > 1}


def roster_empty():
    """선수 명단(Player)이 비면 야구 예외에서 선수 이름이 빠져 모두 가려진다."""
    return not Player.objects.exists()


def _model_url():
    """원문을 보내므로 https 나 사설·로컬 주소만 받는다."""
    url = os.environ.get("LLMOPS_PII_URL", "").strip().rstrip("/")
    if not url:
        return ""
    try:
        urlsplit(url).port  # 잘못된 대괄호·포트는 ValueError
        docker_host = urlsplit(url).hostname == "host.docker.internal" and langfuse_admin._http_url(url)
        if langfuse_admin._secure_host(url) or docker_host:
            return url
    except ValueError:
        pass
    log.warning("LLMOPS_PII_URL ignored: use https or a private address")
    return ""


def model_ready():
    url = _model_url()
    try:
        return bool(url) and httpx.get(f"{url}/health", timeout=TIMEOUT, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


def _span(item, length):
    start, end, score = int(item["start"]), int(item["end"]), float(item["score"])
    if not 0 <= start < end <= length:
        raise ValueError("span out of range")
    return {"start": start, "end": end, "label": str(item["label"]), "score": score}


def _model_spans(texts):
    """텍스트별 모델 구간. 모델이 꺼져 있거나 실패하면 None."""
    url = _model_url()
    if not url:
        return None
    timeout = min(TIMEOUT + sum(map(len, texts)) / 1000, MAX_TIMEOUT)
    try:
        response = httpx.post(f"{url}/label", json={"texts": texts}, timeout=timeout, trust_env=False)
        response.raise_for_status()
        results = response.json()["results"]
        if len(results) != len(texts):
            raise ValueError("result count")
        return [[_span(item, len(text)) for item in rows] for text, rows in zip(texts, results)]
    except Exception as exc:  # 예외 메시지에는 원문이 섞일 수 있어 종류만 남긴다
        log.warning("pii model failed: %s", type(exc).__name__)
        return None


def _join(text, spans):
    """모델은 한 값을 조각으로 준다(" 박서" + "준"). 같은 종류가 붙어 있거나 사이가 공백·쉼표뿐이면 하나로 잇는다."""
    joined = []  # [start, end, kind, score]
    for span in sorted(spans, key=lambda item: item["start"]):
        kind = "날짜" if span["label"] == DATE_LABEL else MODEL_KINDS.get(span["label"], "비밀값")
        start, end = span["start"], span["end"]
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start == end:
            continue
        last = joined[-1] if joined else None
        if last and last[2] == kind and not text[last[1]:start].strip(" ,"):
            last[1], last[3] = max(last[1], end), min(last[3], span["score"])
        else:
            joined.append([start, end, kind, span["score"]])
    return joined


def _digits_around(text, start, end):
    """구간을 양옆에 이어진 숫자와 번호 구분자까지 넓혀 센 숫자 개수. 모델이 번호를 조각내도 함께 센다."""
    number = "0123456789-–./ "
    while start and text[start - 1] in number:
        start -= 1
    while end < len(text) and text[end] in number:
        end += 1
    return sum(char.isdigit() for char in text[start:end])


def _outside(text, spans, cuts):
    """cuts(겹치지 않고 정렬된 구간)를 뺀 나머지 중 글자·숫자가 있는 조각만. 앞뒤 공백·쉼표는 덜어낸다."""
    out = []
    for start, end, kind, score in spans:
        edges = [start, *(edge for c_start, c_end, *_ in cuts if c_start < end and c_end > start
                          for edge in (c_start, c_end)), end]
        for left, right in zip(edges[::2], edges[1::2]):
            while left < right and (text[left].isspace() or text[left] == ","):
                left += 1
            while right > left and (text[right - 1].isspace() or text[right - 1] == ","):
                right -= 1
            if any(char.isalnum() for char in text[left:right]):
                out.append((left, right, kind, score))
    return out


def _merge(spans):
    """겹치는 구간을 합친다. 종류는 가장 긴 것(같으면 규칙이 먼저), 점수는 가장 높은 것."""
    merged = []  # [start, end, kind, score, longest]
    for start, end, kind, score in sorted(spans, key=lambda item: item[0]):
        if merged and start < merged[-1][1]:
            group = merged[-1]
            group[1], group[3] = max(group[1], end), max(group[3], score)
            if end - start > group[4]:
                group[2], group[4] = kind, end - start
        else:
            merged.append([start, end, kind, score, end - start])
    return [tuple(group[:4]) for group in merged]


def _public(text, names):
    """글에서 공개 이름이 나오는 구간(겹치면 합침). "올림픽로 25"는 "올림픽로 250" 안에서는 찾지 않는다."""
    found = []
    for name in names:
        start = text.find(name)
        while start != -1:
            end = start + len(name)
            following = text[end:end + 1]
            if not (name[-1].isdigit() and (following.isdigit() or following == "-")):
                found.append((start, end, "", 1.0))
            start = text.find(name, start + 1)
    return _merge(found)


def _label(text, model_spans, names):
    tokens = [(m.start(), m.end(), PLACEHOLDERS.get(m[1], m[1])) for m in TOKEN.finditer(text)]
    hits = [(m.start(), m.end(), kind, 1.0) for kind, pattern in RULES for m in pattern.finditer(text)
            if kind != "카드번호" or _luhn(m[0])]
    # 숫자가 8자리 미만이면 계좌번호가 아니다(모델이 "1위(75승 60패" 같은 승패 기록을 계좌로 본다).
    pieces = [piece for piece in _join(text, model_spans or [])
              if piece[2] != "계좌번호" or _digits_around(text, *piece[:2]) >= 8]
    public = _public(text, names) if pieces else []
    kept, dates = [], []
    for start, end, kind, score in pieces:
        if kind == "날짜":
            dates.append((start, end, kind, score))
            continue
        # 모델이 준 종류와 관계없이, 공개 이름 안의 부분은 남기고 벗어난 부분만 가린다.
        hits += _outside(text, [(start, end, kind, score)], public)
        kept += [(p_start, p_end, kind, score) for p_start, p_end, *_ in public if p_start < end and p_end > start]
    masked = _merge(_outside(text, hits, tokens))

    def shown(spans):  # 가린 구간과 겹치면 표시에서 뺀다
        return [s for s in _outside(text, spans, tokens) if not any(s[0] < m[1] and m[0] < s[1] for m in masked)]

    kept, dates = shown(_merge(kept)), shown(_merge(dates))
    marks = sorted([*((s, e, kind, "masked", f"[{kind}]") for s, e, kind, _ in masked),
                    *((s, e, kind, "masked", text[s:e]) for s, e, kind in tokens),
                    *((s, e, kind, "kept", text[s:e]) for s, e, kind, _ in kept),
                    *((s, e, kind, "date", text[s:e]) for s, e, kind, _ in dates)])
    out, spans, cursor, length = [], [], 0, 0
    for start, end, kind, mark, chunk in marks:
        if start < cursor:
            continue
        before = text[cursor:start]
        out += [before, chunk]
        length += len(before)
        spans.append({"start": length, "end": length + len(chunk), "kind": kind, "mark": mark})
        length += len(chunk)
        cursor = end
    out.append(text[cursor:])
    missed_name = PERSON_CUE.search(text) and "이름" not in {kind for _, _, kind, *_ in [*masked, *tokens]}
    birthday = BIRTH_CUE.search(text) and ("날짜" in {piece[2] for piece in pieces} or DATE.search(text))
    # 모델이 없거나 실패했으면 절대 "없음"이 아니다.
    if (model_spans is None or kept or any(score < LOW_SCORE for *_, score in masked)
            or missed_name or birthday or HEALTH_CUE.search(text)):
        status = "check"
    else:
        status = "masked" if masked or tokens else "none"
    return {"masked": "".join(out), "spans": spans, "status": status, "model": model_spans is not None}


def label_many(texts, names=None):
    """여러 글을 모델 요청 한 번, DB 조회 한 번으로 판정한다."""
    texts = [str(text or "") for text in texts]
    names = public_names() if names is None else names
    found = _model_spans(texts) if texts else []
    return [_label(text, None if found is None else found[index], names) for index, text in enumerate(texts)]


def label(text, names=None):
    return label_many([text], names)[0]


def worst(results):
    statuses = {result["status"] for result in results}
    return "check" if "check" in statuses else "masked" if "masked" in statuses else "none"


def counts(results):
    """종류별로 가린 개수. 값은 담지 않는다."""
    return dict(Counter(span["kind"] for result in results for span in result["spans"] if span["mark"] == "masked"))
