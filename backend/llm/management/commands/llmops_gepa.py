"""검수한 대화(kbo-user-classifier)의 학습용으로 질문 분류 문구를 GEPA 로 다듬고 시험용에서 현재 문구와 비교한다.

기본은 dry-run(모델 호출 없음). 새 문구는 --output 파일로만 내보내며 코드·Langfuse 프롬프트에 적용하지 않는다.
gepa 는 llm/v2/evaluation/requirements-gepa.txt 로 따로 설치한다. 사용법: docs/LLMOPS.md."""
import difflib
import hashlib
import json
import math
import os
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from django.core.management.base import BaseCommand, CommandError
from langchain_core.messages import AIMessage, HumanMessage
from langsmith import tracing_context

from llm.service import langfuse_admin, langfuse_tracing, usage
from llm.service.llmops_eval import USER_DATASETS
from llm.service.llmops_prompts import RATES
from llm.v2.middleware import jev_guidelines as jev

DATASET = USER_DATASETS["classifier"]
JEV_USD_PER_TOKEN = 0.042 / 1_000_000  # openrouter.ai/typesafe/jev-1.13 입력 단가. 출력은 무료
REFLECTION_MODEL = "gpt-6-luna"
REFLECTION_MAX_TOKENS = 4000
MIN_ITEMS = 60  # 학습용·시험용 각각. 사용자 미확정, 이슈 추천값
SIMILARITY = 0.8  # ponytail: 글자 비교(O(n²))라 뜻만 같은 표현은 못 잡고 수천 문항이면 느리다. 필요하면 임베딩 유사도로 바꾼다
RUNS = 3
MINIBATCH = 3  # GEPA 기본 reflection_minibatch_size
MAX_CONSECUTIVE_FAILURES = 5
PROGRESS_MARKS = ("Base program full valset score", "Proposed new text for", "Found a better program")
METRICS = {"exact": "완전 일치", "missed": "빠뜨린 기능", "extra": "더 고른 기능", "guard": "허용/거절",
           "course_request": "코스 요청", "failed": "실패"}
SOURCES = {"user-review": "실제 대화", "synthetic": "새로 만든 질문"}  # 없거나 모르는 값은 "미상"
LEDGER = Path(__file__).resolve().parents[2] / "v2" / "evaluation" / "gepa_used_test.json"
INSTALL = "pip install -r backend/llm/v2/evaluation/requirements-gepa.txt"
REFLECTION_TEMPLATE = """KBO 야구 직관 챗봇의 질문 분류기는 이번 질문과 최근 대화를 읽고 "{name}" 기능이 필요한지 확률로 판단합니다.
아래 지침이 그 판단 기준이고 확률이 0.5 이상이면 기능을 고릅니다. 기능은 여러 개를 함께 고를 수 있고 기능마다 지침이 따로 있습니다.

현재 지침:
```
<curr_param>
```

분류 결과와 채점:
```
<side_info>
```

새 지침을 한국어 한 문단으로 다시 쓰세요.
- 누락과 과선택을 줄이고 맞게 판단한 경우는 유지합니다.
- 예시 질문의 문장과 고유명사를 베끼지 말고 일반 기준으로 씁니다.
- 다른 기능이 맡는 범위를 가져오지 말고 현재 지침보다 크게 길어지지 않게 씁니다.
새 지침만 ``` 블록 안에 적으세요."""


class CapReached(Exception):
    """비용 상한에 닿아 더 부르지 않는다."""


class ProviderDown(Exception):
    """호출이 연속으로 실패해 멈춘다."""


class EmptyProposal(Exception):
    """reflection 응답에 새 문구가 없다."""


class Run:
    """실행 한 번의 비용·호출·실패 기록."""

    def __init__(self, cap):
        self.cap = self.limit = cap
        self.spent = 0.0
        self.calls, self.errors = Counter(), Counter()
        self.retries = self.failed_items = self.failed_reflections = self.streak = 0
        self.capped = False

    @property
    def down(self):
        return self.streak >= MAX_CONSECUTIVE_FAILURES

    def reserve(self, estimate, kind):
        """부르기 전에 확인한다. 연속 실패로 멈췄거나 추정 비용까지 더해 한도를 넘으면 부르지 않는다."""
        if self.down:  # GEPA 는 실패한 reflection 을 스스로 한 번 더 부른다
            raise ProviderDown
        if self.spent + estimate > self.limit:
            self.capped = True
            raise CapReached
        self.calls[kind] += 1

    def fail(self, exc):
        self.errors[type(exc).__name__] += 1
        self.streak += 1
        if self.down:
            raise ProviderDown from exc


# ── 문항 ─────────────────────────────────────────────────────────────────────
def load_rows(path, dataset=DATASET):
    """--input 파일이나 Langfuse 데이터셋의 문항. 모양은 llmops_eval.save_dataset_item 과 같다."""
    if path:
        try:
            rows = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"문항 파일을 읽지 못했어요: {path}") from exc
        if not isinstance(rows, list):
            raise CommandError("문항 파일은 JSON 배열이어야 해요.")
        return rows
    if not (langfuse_tracing.configured() and langfuse_admin.configured()):
        raise CommandError("Langfuse 가 설정되지 않았어요. LANGFUSE_* 를 설정하거나 --input 파일을 주세요.")
    lf = langfuse_tracing.client()
    try:
        items = list(langfuse_tracing.paged(
            lambda page, limit: lf.api.dataset_items.list(dataset_name=dataset, page=page, limit=limit)))
    except Exception as exc:
        raise CommandError(f"{dataset} 데이터셋을 읽지 못했어요({type(exc).__name__}).") from exc
    keys = ("id", "status", "input", "expected_output", "metadata")
    return [{"dataset_item": item, **{key: getattr(item, key, None) for key in keys}} for item in items]


def _item(row):
    value, expected, meta = row["input"], row["expected_output"], row["metadata"]
    question, history, capabilities = value["question"], value.get("history") or [], expected["capabilities"]
    if not (isinstance(question, str) and question.strip() and isinstance(capabilities, list)
            and set(capabilities) <= set(jev.CAPABILITIES) and expected["guard"] in jev.GUARD_CRITERIA
            and expected["course_request"] in jev.COURSE_REQUEST_CRITERIA and meta["split"] in ("train", "test")
            and all(message["role"] in ("human", "ai") for message in history)):
        raise ValueError("invalid item")
    return {
        "id": str(row["id"]), "question": question, "split": meta["split"], "dataset_item": row.get("dataset_item"),
        "source": SOURCES.get(meta.get("source"), "미상"),
        "history": [(AIMessage if m["role"] == "ai" else HumanMessage)(str(m["content"])) for m in history],
        "expected": {"guard": expected["guard"], "capabilities": sorted(set(capabilities)),
                     "course_request": expected["course_request"]},
    }


def parse_items(rows):
    """보관(ARCHIVED) 문항은 빼고 id 순서로. 형식이 다른 문항이 있으면 실행하지 않는다."""
    items, bad = [], []
    for index, row in enumerate(rows):
        try:
            if not str(row.get("status") or "").upper().endswith("ARCHIVED"):
                items.append(_item(row))
        except (AttributeError, KeyError, TypeError, ValueError):  # 질문 글은 오류에 싣지 않는다
            bad.append(str((row.get("id") if isinstance(row, dict) else None) or f"#{index}")[:80])
    if bad:
        raise CommandError(f"형식이 맞지 않는 문항 {len(bad)}개: {', '.join(bad[:10])}")
    if len({item["id"] for item in items}) != len(items):
        raise CommandError("같은 id 의 문항이 있어요.")
    return sorted(items, key=lambda item: item["id"])


def _normalize(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def similar(a, b):
    """정규화한 두 질문이 같거나 비슷한가."""
    if a == b:
        return True
    matcher = difflib.SequenceMatcher(None, *sorted((a, b)), autojunk=False)
    return (matcher.real_quick_ratio() >= SIMILARITY and matcher.quick_ratio() >= SIMILARITY
            and matcher.ratio() >= SIMILARITY)


def _texts(item):
    """비교용으로 정규화한 (분류 대상 질문, 앞 대화의 사람 발화들)."""
    return _normalize(item["question"]), [_normalize(m.content) for m in item["history"] if m.type == "human"]


def leaks(a, b):
    """한 문항의 질문이 다른 문항의 질문이나 앞 대화 사람 발화와 같거나 비슷한가. 앞 대화끼리만 겹치는 것(네·고마워)은 뺀다."""
    (question_a, said_a), (question_b, said_b) = _texts(a), _texts(b)
    return (any(similar(question_a, text) for text in (question_b, *said_b))
            or any(similar(question_b, text) for text in said_a))


def split_train(items):
    """학습용을 (개선용, 선택용)으로 반씩. 질문이 새는 문항끼리는 한 묶음이라 한쪽에만 간다. 같은 입력이면 같은 결과."""
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(items)):
        for j in range(i):
            if leaks(items[i], items[j]):
                parent[root(i)] = root(j)
    groups = {}
    for i, item in enumerate(items):
        groups.setdefault(root(i), []).append(item)
    improve, select = [], []
    for group in sorted(groups.values(), key=lambda g: hashlib.sha256(min(x["id"] for x in g).encode()).hexdigest()):
        (select if len(select) <= len(improve) else improve).extend(group)
    return improve, select


def overlaps(train, test):
    """학습용과 시험용 사이에 질문이 새는 (학습용 id, 시험용 id)."""
    return [(a["id"], b["id"]) for b in test for a in train if leaks(a, b)]


# ── 비교에 쓴 시험 문항 기록 ────────────────────────────────────────────────
def _question_hash(question):
    return hashlib.sha256(_normalize(question).encode()).hexdigest()


def _write_json(path, value):
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)


def read_ledger(path):
    if not path.exists():
        return []
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["used"]
        return [{**entry, "id": str(entry["id"]), "question_sha256": str(entry["question_sha256"])} for entry in entries]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CommandError(f"시험 문항 기록을 읽지 못했어요: {path}") from exc


def used_before(test, entries):
    ids, hashes = {e["id"] for e in entries}, {e["question_sha256"] for e in entries}
    return [item["id"] for item in test if item["id"] in ids or _question_hash(item["question"]) in hashes]


def record_used(path, test):
    """비교를 시작할 시험 문항을 기록에 합친다. 그사이 다른 실행이 기록한 문항이 있으면 쓰지 않고 그 id 를 돌려준다."""
    # ponytail: 읽기와 쓰기 사이의 짧은 경합은 남는다. 동시에 여러 번 돌리게 되면 파일을 잠근다
    entries = read_ledger(path)
    if used := used_before(test, entries):
        return used
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_json(path, {
        "note": "llmops_gepa 가 유료 비교를 시작한 시험 문항. 다음 실행은 시험용으로 받지 않습니다. 지우지 마세요.",
        "used": [*entries, *({"id": item["id"], "question_sha256": _question_hash(item["question"]), "used_at": stamp}
                             for item in test)],
    })
    return []


# ── 모델 호출 ───────────────────────────────────────────────────────────────
def jev_estimate(item, instructions):
    """분류 한 번의 비용 상한 추정. 한국어는 토큰이 글자보다 적어 글자 1개를 1토큰으로 센다."""
    fixed = [jev.GUARD_INSTRUCTIONS, jev.GUARD_CRITERIA, jev.COURSE_REQUEST_INSTRUCTIONS,
             jev.COURSE_REQUEST_CRITERIA, instructions]
    state = jev.state_text(item["question"], item["history"])
    return (len(json.dumps(fixed, ensure_ascii=False)) + len(state)) * JEV_USD_PER_TOKEN


def predict(item, instructions, run):
    """운영 분류 경로(classify)로 한 문항을 판정한다. 한 번 다시 시도하고 그래도 실패하면 None."""
    for attempt in (1, 2):
        estimate = jev_estimate(item, instructions)
        run.reserve(estimate, "jev")
        meter = usage.Meter()
        token = usage._meter.set(meter)  # classify 가 record_external 로 남기는 usage 를 받는다
        try:
            decision = jev.classify(item["question"], item["history"], capability_instructions=instructions)
        except Exception as exc:
            run.fail(exc)
            run.retries += attempt == 1
            continue
        finally:
            usage._meter.reset(token)
            tokens, _, calls, unknown = meter.totals()
            run.spent += estimate if unknown or not calls else tokens * JEV_USD_PER_TOKEN
        run.streak = 0
        return {"guard": "PASS" if decision["allowed"] else "NON_PASS", "capabilities": decision["capabilities"],
                "course_request": decision["course_request"]}
    run.failed_items += 1
    return None


def _reflection_client():
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=REFLECTION_MODEL, timeout=120, max_retries=0, reasoning_effort="medium",
                      use_responses_api=True, max_tokens=REFLECTION_MAX_TOKENS)


def _reflection_cost(input_tokens, output_tokens):
    rate = RATES[REFLECTION_MODEL]
    return (input_tokens * rate["input"] + output_tokens * rate["output"]) / 1_000_000


def _reflector(client, run):
    from gepa.strategies.instruction_proposal import InstructionProposalSignature

    def reflect(prompt):
        estimate = _reflection_cost(len(str(prompt)), REFLECTION_MAX_TOKENS)
        run.reserve(estimate, "reflection")
        try:
            reply = client.invoke(prompt)
        except Exception as exc:
            run.spent += estimate
            run.failed_reflections += 1
            run.fail(exc)
            raise  # GEPA 가 한 번 더 부르고, 그래도 실패하면 이번 제안을 건너뛴다
        meta = reply.usage_metadata or {}
        tokens = meta.get("input_tokens"), meta.get("output_tokens")
        run.spent += estimate if None in tokens else _reflection_cost(*tokens)
        text = reply.text
        # 추론이 출력 상한을 다 쓰면 빈 답이 온다. GEPA 는 빈 문구도 후보로 받으므로 실패로 센다
        if not InstructionProposalSignature.output_extractor(text)["new_instruction"]:
            empty = EmptyProposal()
            run.failed_reflections += 1
            run.fail(empty)
            raise empty
        run.streak = 0
        return text

    return reflect


# ── 채점·개선·비교 ──────────────────────────────────────────────────────────
def grade(item, actual):
    """문항 하나의 채점. 실패한 호출은 맞은 것이 없고 누락·과선택은 세지 않는다."""
    if actual is None:
        return {**dict.fromkeys(METRICS, 0), "failed": 1}
    expected = item["expected"]
    want, got = set(expected["capabilities"]), set(actual["capabilities"])
    return {"exact": int(want == got), "missed": len(want - got), "extra": len(got - want),
            "guard": int(actual["guard"] == expected["guard"]),
            "course_request": int(actual["course_request"] == expected["course_request"]), "failed": 0}


def _require_train(items):
    if any(item["split"] != "train" for item in items):
        raise RuntimeError("시험용 문항이 개선 과정에 들어왔어요.")


class ClassifierAdapter:
    """GEPA 에 붙이는 분류기(gepa.core.adapter.GEPAAdapter). 학습용 문항만 받는다."""
    propose_new_texts = None  # GEPA 기본 reflection 을 쓴다

    def __init__(self, run):
        self.run = run

    def evaluate(self, batch, candidate, capture_traces=False):
        from gepa.core.adapter import EvaluationBatch
        _require_train(batch)
        actuals = [predict(item, candidate, self.run) for item in batch]
        return EvaluationBatch(
            outputs=actuals, scores=[float(grade(item, actual)["exact"]) for item, actual in zip(batch, actuals)],
            trajectories=list(zip(batch, actuals)) if capture_traces else None)

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        records = {}
        for name in components_to_update:
            for item, actual in eval_batch.trajectories:
                if actual is None:
                    continue
                want, got = set(item["expected"]["capabilities"]), set(actual["capabilities"])
                if name in want - got:
                    verdict = "골라야 하는데 고르지 않았습니다(누락)."
                elif name in got - want:
                    verdict = "고르면 안 되는데 골랐습니다(과선택)."
                elif name in want:
                    verdict = "맞게 골랐습니다. 계속 골라야 합니다."
                else:
                    verdict = "맞게 뺐습니다. 계속 제외해야 합니다."
                records.setdefault(name, []).append({
                    "Inputs": jev.state_text(item["question"], item["history"]),
                    "Generated Outputs": ", ".join(sorted(got)) or "(없음)",
                    "Feedback": f"{name}: {verdict} 정답 기능 전체: {', '.join(sorted(want)) or '(없음)'}",
                })
        return records


def _wrong_components(state, trajectories, subsample_scores, candidate_idx, candidate):
    """GEPA module_selector: 이번 묶음에서 누락·과선택이 난 기능의 문구만 고친다."""
    return sorted({name for item, actual in trajectories if actual
                   for name in set(item["expected"]["capabilities"]) ^ set(actual["capabilities"])})


class Best:
    """GEPA callback: 중간에 멈춰도 선택용에서 가장 좋았던 문구를 갖고 있는다."""

    def __init__(self):
        self.candidate, self.seed_score, self.score = dict(jev.CAPABILITY_INSTRUCTIONS), None, None

    def on_valset_evaluated(self, event):
        if event["iteration"] == 0:
            self.seed_score = event["average_score"]
        if event["is_best_program"]:
            self.candidate, self.score = dict(event["candidate"]), event["average_score"]


def optimize_instructions(improve, select, run, client, max_metric_calls, log):
    """학습용(개선용·선택용)만으로 GEPA 를 돌린다. 상한·연속 실패로 멈추면 그때까지의 결과를 돌려준다."""
    from gepa import optimize
    _require_train([*improve, *select])
    best = Best()

    def progress(message):  # 채점·제안 줄만 남긴다. GEPA 의 상세 로그와 오류 원문(provider 응답·traceback)은 출력하지 않는다
        line = str(message).partition("\n")[0]
        if line.startswith("Iteration") and any(mark in line for mark in PROGRESS_MARKS):
            log(line[:120])

    try:
        optimize(
            seed_candidate=dict(jev.CAPABILITY_INSTRUCTIONS), trainset=improve, valset=select,
            adapter=ClassifierAdapter(run), reflection_lm=_reflector(client, run),
            reflection_prompt_template={name: REFLECTION_TEMPLATE.replace("{name}", name) for name in jev.CAPABILITIES},
            module_selector=_wrong_components, max_metric_calls=max_metric_calls,
            # 선택용을 다 맞히면 더 나은 문구를 가릴 수 없으므로 남은 호출을 쓰지 않는다
            stop_callbacks=[lambda state: run.capped or run.down or best.score == 1.0], callbacks=[best],
            logger=SimpleNamespace(log=progress), seed=0)
    except (CapReached, ProviderDown):
        pass
    return best


def compare(test, candidate, run):
    """현재 문구와 새 문구를 각 3회. 전체·출처별 합계와 중앙값, 그리고 문항별 판정을 돌려준다."""
    answers = {"current": defaultdict(list), "new": defaultdict(list)}
    for _ in range(RUNS):
        for prompt, text in (("current", jev.CAPABILITY_INSTRUCTIONS), ("new", candidate)):
            for item in test:
                answers[prompt][item["id"]].append(predict(item, text, run))
    report = {}
    for name in ("전체", *SOURCES.values(), "미상"):
        chosen = [item for item in test if name in ("전체", item["source"])]
        if not chosen:
            continue
        report[name] = {"items": len(chosen)}
        for prompt in answers:
            runs = [{key: sum(grade(item, answers[prompt][item["id"]][index])[key] for item in chosen)
                     for key in METRICS} for index in range(RUNS)]
            report[name][prompt] = {"median": {key: statistics.median(r[key] for r in runs) for key in METRICS},
                                    "runs": runs}
    return report, answers


def log_experiments(dataset, test, answers):
    """비교 결과를 기존 실험과 같은 모양(문항별 experiment_score)으로 Langfuse 에 남긴다. 모델은 부르지 않는다.

    Langfuse 실험 화면과 llmops_eval.compare_experiments 로 현재·새 문구를 나란히 볼 수 있다.
    """
    from langfuse import Evaluation
    lf = langfuse_tracing.client()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def score(*, output, **kwargs):
        return Evaluation(name="experiment_score", value=output["exact_rate"])

    names = {}
    for prompt, by_item in answers.items():
        outputs = {item["id"]: {"exact_rate": sum(grade(item, a)["exact"] for a in by_item[item["id"]]) / RUNS,
                                "runs": by_item[item["id"]]} for item in test}
        names[prompt] = f"{dataset}:gepa-{prompt}:{stamp}"
        result = lf.run_experiment(
            name=f"kbo-{dataset}", run_name=names[prompt], data=[item["dataset_item"] for item in test],
            task=lambda *, item, _outputs=outputs, **kwargs: _outputs[item.id], evaluators=[score],
            max_concurrency=1, metadata={"prompt": prompt})
        if len(result.item_results) != len(test):
            raise RuntimeError("일부 문항이 기록되지 않았어요.")
    return names


def _require_gepa():
    try:
        import gepa  # noqa: F401
    except ImportError as exc:
        raise CommandError(f"gepa 패키지가 없어요. {INSTALL} 로 설치한 뒤 다시 실행하세요.") from exc


class Command(BaseCommand):
    help = "검수한 대화로 질문 분류 문구를 GEPA 로 다듬고 현재 문구와 비교합니다. 기본은 dry-run 입니다."

    def add_arguments(self, parser):
        parser.add_argument("--dataset", default=DATASET, help=f"문항을 읽을 Langfuse 데이터셋(기본 {DATASET})")
        parser.add_argument("--input", type=Path, help="Langfuse 대신 읽을 문항 JSON 배열")
        parser.add_argument("--run", action="store_true", help="실제로 모델을 부릅니다(유료)")
        parser.add_argument("--max-cost", type=float, help="개선과 비교를 합친 비용 상한 USD(--run 에 필요)")
        parser.add_argument("--output", type=Path, help="결과를 쓸 새 파일(--run 에 필요)")
        parser.add_argument("--max-metric-calls", type=int, help="개선 단계 분류 호출 수(기본: 선택용 문항 수 × 20)")
        parser.add_argument("--min-train", type=int, default=MIN_ITEMS, help="학습용 최소 문항(사용자 미확정, 이슈 추천값 60)")
        parser.add_argument("--min-test", type=int, default=MIN_ITEMS, help="시험용 최소 문항(사용자 미확정, 이슈 추천값 60)")
        parser.add_argument("--ledger", type=Path, default=LEDGER, help="비교에 쓴 시험 문항 기록 파일")

    def handle(self, *args, **options):
        items = parse_items(load_rows(options["input"], options["dataset"]))
        train = [item for item in items if item["split"] == "train"]
        test = [item for item in items if item["split"] == "test"]
        improve, select = split_train(train)
        entries = read_ledger(options["ledger"])
        calls = options["max_metric_calls"]
        calls = 20 * len(select) if calls is None else calls
        self._describe(train, improve, select, test, calls, options)

        problems = []
        if len(train) < options["min_train"]:
            problems.append(f"학습용 문항이 {len(train)}개라 최소 {options['min_train']}개에 못 미쳐요.")
        if len(test) < options["min_test"]:
            problems.append(f"시험용 문항이 {len(test)}개라 최소 {options['min_test']}개에 못 미쳐요.")
        if not test:
            problems.append("시험용 문항이 없어요.")
        if not (improve and select):
            problems.append("학습용을 개선용과 선택용으로 나눌 수 없어요(문항이 없거나 모두 비슷한 질문·이어진 대화예요).")
        if pairs := overlaps(train, test):
            found = ", ".join(f"{a} ~ {b}" for a, b in pairs[:10])
            problems.append(f"학습용과 시험용에 같거나 비슷한 질문(앞 대화 포함)이 {len(pairs)}쌍 있어요: {found}")
        if used := used_before(test, entries):
            problems.append(f"이미 비교에 쓴 시험 문항이 {len(used)}개 있어요: {', '.join(used[:10])}. "
                            "새 문항으로 바꾸거나 학습용으로 옮기세요.")
        if problems:
            raise CommandError("실행하지 않았어요.\n" + "\n".join(problems))
        if not options["run"]:
            self.stdout.write(f"실행하려면 --run --max-cost <USD> --output <새 파일> (gepa 필요: {INSTALL})")
            return
        self._run(improve, select, test, calls, options)

    def _describe(self, train, improve, select, test, calls, options):
        sources = {name: Counter(item["source"] for item in group) for name, group in (("학습용", train), ("시험용", test))}
        sample = [jev_estimate(item, jev.CAPABILITY_INSTRUCTIONS) for item in [*train, *test]]
        unit = statistics.fmean(sample) if sample else 0.0
        optimizing = calls + 2 * MINIBATCH + len(select)  # GEPA 는 한 번 도는 중에는 호출 상한을 넘길 수 있다
        comparing = len(test) * 2 * RUNS
        reflections = calls // 3
        cost = (optimizing + comparing) * unit + reflections * _reflection_cost(3000, REFLECTION_MAX_TOKENS)
        rate = RATES[REFLECTION_MODEL]
        lines = [
            "--run: 검사를 통과하면 모델을 부릅니다(유료)." if options["run"] else "dry-run: 모델을 부르지 않습니다.",
            f"문항: 학습용 {len(train)}(개선용 {len(improve)}, 선택용 {len(select)}), 시험용 {len(test)}",
            *(f"{name} 출처: " + ", ".join(f"{source} {n}" for source, n in sorted(count.items()))
              for name, count in sources.items()),
            f"최소 문항: 학습용 {options['min_train']}, 시험용 {options['min_test']} (60 은 사용자 미확정, 이슈 추천값)",
            f"예상 호출: 분류 개선 최대 {optimizing} + 비교 {comparing}(시험용 {len(test)} × 문구 2 × {RUNS}회), "
            f"reflection 약 {reflections}",
            f"예상 비용: 약 ${cost:.2f}(jev-1.13 입력 $0.042/1M, {REFLECTION_MODEL} 입력 ${rate['input']}·"
            f"출력 ${rate['output']}/1M, 글자 1개=1토큰). 실제로 넘지 않는 값은 --max-cost 입니다.",
        ]
        for line in lines:
            self.stdout.write(line)

    def _run(self, improve, select, test, calls, options):
        cap, output, ledger = options["max_cost"], options["output"], options["ledger"]
        if cap is None or not math.isfinite(cap) or cap <= 0:
            raise CommandError("--run 에는 0보다 큰 --max-cost(USD)가 필요해요.")
        if output is None or output.exists() or not output.parent.is_dir():
            raise CommandError("--output 에 아직 없는 새 파일 경로를 주세요.")
        if not os.access(ledger.parent, os.W_OK):
            raise CommandError(f"시험 문항 기록을 쓸 수 없어요: {ledger}")
        if missing := [key for key in ("OPENROUTER_API_KEY", "OPENAI_API_KEY") if not os.environ.get(key)]:
            raise CommandError(f"환경 변수가 필요해요: {', '.join(missing)}")
        _require_gepa()
        reserve = sum(jev_estimate(item, jev.CAPABILITY_INSTRUCTIONS) for item in test) * 2 * RUNS
        minimum = reserve + sum(jev_estimate(item, jev.CAPABILITY_INSTRUCTIONS) for item in select)
        if cap < minimum:
            raise CommandError(f"--max-cost ${cap:g} 로는 비교(${reserve:.4f})와 선택용 첫 채점을 할 수 없어요. "
                               f"${minimum:.4f} 이상이어야 해요.")

        run = Run(cap)
        run.limit = cap - reserve  # 비교에 쓸 몫은 개선 단계가 쓰지 못한다
        with tracing_context(enabled=False):
            best = optimize_instructions(improve, select, run, _reflection_client(), calls, self.stdout.write)
            changed = [name for name in jev.CAPABILITIES if best.candidate[name] != jev.CAPABILITY_INSTRUCTIONS[name]]
            report = {
                "status": "comparing",
                "note": "자동 적용하지 않습니다. capability_instructions 를 검토해 PR 로 반영하세요.",
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "items_from": str(options["input"] or options["dataset"]),
                "models": {"classifier": getattr(jev._client(), "model", None), "reflection": REFLECTION_MODEL},
                "counts": {"improve": len(improve), "select": len(select), "test": len(test),
                           "sources": {"train": Counter(i["source"] for i in [*improve, *select]),
                                       "test": Counter(i["source"] for i in test)}},
                "settings": {"min_train": options["min_train"], "min_test": options["min_test"],
                             "min_items_note": "60 은 사용자 미확정, 이슈 추천값", "max_metric_calls": calls,
                             "similarity": SIMILARITY, "runs": RUNS},
                "optimization": {"seed_score": best.seed_score, "best_score": best.score, "changed": changed},
                "capability_instructions": best.candidate,
                "comparison": None,
                "langfuse_experiments": None,
            }
            _write_json(output, report)  # 비교가 중간에 끊겨도 개선 결과는 남긴다
            run.limit = cap
            answers, used = None, []
            if changed and not run.down:
                used = record_used(ledger, test)  # 유료 비교를 시작하는 문항만 기록한다
                if not used:
                    try:
                        report["comparison"], answers = compare(test, best.candidate, run)
                    except (CapReached, ProviderDown):
                        pass

        report["status"], reason = (
            ("aborted", f"호출이 {MAX_CONSECUTIVE_FAILURES}번 연속 실패해 멈췄어요.") if run.down else
            ("test_used", f"그사이 다른 실행이 시험 문항 {len(used)}개를 비교에 써서 비교하지 않았어요.") if used else
            ("cost_cap", "비용 상한에 닿아 다 하지 못했어요.") if run.capped else
            ("partial_failure", "일부 호출이 실패했어요.") if run.failed_items or run.failed_reflections else
            ("ok", "") if changed else ("no_change", ""))
        report.update(cost={"spent_usd": round(run.spent, 6), "cap_usd": cap}, calls=run.calls, retries=run.retries,
                      failed_items=run.failed_items, failed_reflections=run.failed_reflections, errors=run.errors)
        _write_json(output, report)
        if answers and not options["input"]:  # 파일 문항은 Langfuse 데이터셋에 없어 연결할 곳이 없다
            try:
                report["langfuse_experiments"] = log_experiments(options["dataset"], test, answers)
            except Exception as exc:
                report["langfuse_experiments"] = {"error": type(exc).__name__}
                self.stderr.write(f"Langfuse 실험 기록에 실패했어요({type(exc).__name__}). 비교 결과는 파일에 있어요.")
            _write_json(output, report)
        self._summarize(report, output)
        if reason:
            raise CommandError(f"{reason} 성공한 실행이 아니에요. 결과: {output}")

    def _summarize(self, report, output):
        optimization = report["optimization"]
        self.stdout.write(f"선택용 점수: 현재 {optimization['seed_score']} → 새 {optimization['best_score']}, "
                          f"바뀐 기능: {', '.join(optimization['changed']) or '없음(시험용을 읽지 않았어요)'}")
        for name, group in (report["comparison"] or {}).items():
            values = ", ".join(f"{label} {group['current']['median'][key]}→{group['new']['median'][key]}"
                               for key, label in METRICS.items())
            self.stdout.write(f"{name} {group['items']}문항(3회 중앙값, 현재→새): {values}")
        self.stdout.write(f"상태 {report['status']}, 비용 ${report['cost']['spent_usd']} / 상한 "
                          f"${report['cost']['cap_usd']:g}. 결과 파일: {output}")
