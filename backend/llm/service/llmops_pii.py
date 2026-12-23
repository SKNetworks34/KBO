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
TIMEOUT = 10.0  # 로컬 CPU 추론 한 번. 모델이 느린 기기면 늘린다.
LOW_SCORE = 0.7  # 이보다 낮은 모델 점수가 있으면 "확인 필요"
STATUS_LABELS = {"none": "없음", "masked": "가림", "check": "확인 필요"}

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


def public_names():
    """가리지 않는 공개 이름: DB 의 선수·구장 이름과 구장 주소. 요청당 한 번 읽는다."""
    names = {*Player.objects.values_list("name", flat=True)}
    for pair in Stadium.objects.values_list("stadium_name_ko", "address"):
        names.update(pair)
    return {name.strip() for name in names if name and name.strip()}


def _model_url():
    """원문을 보내므로 https 나 사설·로컬 주소만 받는다."""
    url = os.environ.get("LLMOPS_PII_URL", "").strip().rstrip("/")
    if not url:
        return ""
    docker_host = urlsplit(url).hostname == "host.docker.internal" and langfuse_admin._http_url(url)
    if langfuse_admin._secure_host(url) or docker_host:
        return url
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
    try:
        response = httpx.post(f"{url}/label", json={"texts": texts}, timeout=TIMEOUT, trust_env=False)
        response.raise_for_status()
        results = response.json()["results"]
        if len(results) != len(texts):
            raise ValueError("result count")
        return [[_span(item, len(text)) for item in rows] for text, rows in zip(texts, results)]
    except Exception as exc:  # 예외 메시지에는 원문이 섞일 수 있어 종류만 남긴다
        log.warning("pii model failed: %s", type(exc).__name__)
        return None


def _join_addresses(text, spans):
    """모델은 주소를 조각(시·구·도로명)으로 준다. 공백·쉼표만 사이에 둔 조각은 하나로 잇는다."""
    joined = []
    for span in sorted(spans, key=lambda item: item["start"]):
        last = joined[-1] if joined else None
        if (last and last["label"] == span["label"] == "private_address"
                and not text[last["end"]:span["start"]].strip(" ,")):
            last["end"] = max(last["end"], span["end"])
            last["score"] = min(last["score"], span["score"])
        else:
            joined.append(dict(span))
    return joined


def _outside(text, spans, tokens):
    """이미 있는 토큰과 겹치는 부분을 빼고 앞뒤 공백을 덜어낸다."""
    out = []
    for start, end, kind, score in spans:
        cuts = [start, *(edge for t_start, t_end, _ in tokens if t_start < end and t_end > start
                         for edge in (t_start, t_end)), end]
        for left, right in zip(cuts[::2], cuts[1::2]):
            while left < right and text[left].isspace():
                left += 1
            while right > left and text[right - 1].isspace():
                right -= 1
            if left < right:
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


def _label(text, model_spans, names):
    tokens = [(m.start(), m.end(), PLACEHOLDERS.get(m[1], m[1])) for m in TOKEN.finditer(text)]
    hits = [(m.start(), m.end(), kind, 1.0) for kind, pattern in RULES for m in pattern.finditer(text)
            if kind != "카드번호" or _luhn(m[0])]
    kept, dates = [], []
    for span in _join_addresses(text, model_spans or []):
        start, end, name = span["start"], span["end"], span["label"]
        if name == DATE_LABEL:
            dates.append((start, end, "날짜", span["score"]))
        elif name in ("private_person", "private_address") and text[start:end].strip() in names:
            kept.append((start, end, MODEL_KINDS[name], span["score"]))
        else:
            hits.append((start, end, MODEL_KINDS.get(name, "비밀값"), span["score"]))
    masked = _merge(_outside(text, hits, tokens))

    def shown(spans):  # 가린 구간과 겹치면 표시에서 뺀다
        return [s for s in _outside(text, spans, tokens) if not any(s[0] < m[1] and m[0] < s[1] for m in masked)]

    kept, dates = shown(kept), shown(dates)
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
    # 모델이 없거나 실패했으면 절대 "없음"이 아니다.
    if model_spans is None or kept or any(score < LOW_SCORE for *_, score in masked):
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
