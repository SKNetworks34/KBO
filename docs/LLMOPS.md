# Langfuse 셀프호스트 LLMOps (MVP)

로컬 Docker로 Langfuse를 띄워 v2 채팅 한 턴을 추적하고, 👍/👎 피드백을 score로 연결하며, 👎 사례를 평가 후보 JSONL로 내보낸다. LangSmith 클라우드는 쓰지 않는다.

## 띄우기

1. 루트에 `.env.langfuse`(커밋 금지)를 만들고 아래 키를 채운다. 비밀값은 기본값이 없으므로 비우면 compose가 실패한다.

생성 예:

```bash
openssl rand -hex 32   # NEXTAUTH_SECRET, LANGFUSE_SALT, REDIS_AUTH, CLICKHOUSE_PASSWORD, MINIO_ROOT_PASSWORD, LANGFUSE_POSTGRES_PASSWORD
openssl rand -hex 32   # LANGFUSE_ENCRYPTION_KEY 는 64 hex(32바이트) 필요 — 동일 명령
```

```bash
NEXTAUTH_URL=http://localhost:3100
NEXTAUTH_SECRET=
LANGFUSE_SALT=
LANGFUSE_ENCRYPTION_KEY=
CLICKHOUSE_PASSWORD=
MINIO_ROOT_PASSWORD=
REDIS_AUTH=
LANGFUSE_POSTGRES_PASSWORD=
LANGFUSE_PUBLIC_KEY=       # UI에서 발급하거나 INIT 키로 부트스트랩
LANGFUSE_SECRET_KEY=
LANGFUSE_INIT_ORG_ID=kbo
LANGFUSE_INIT_ORG_NAME=KBO
LANGFUSE_INIT_PROJECT_ID=kbo-chat
LANGFUSE_INIT_PROJECT_NAME=kbo-chat
LANGFUSE_INIT_USER_EMAIL=
LANGFUSE_INIT_USER_NAME=
LANGFUSE_INIT_USER_PASSWORD=
```

2. 기동:

```bash
docker compose -f docker-compose.langfuse.yml --env-file .env.langfuse up -d
curl -sS http://127.0.0.1:3100/api/public/health
```

웹 UI는 `http://localhost:3100`. 프로젝트 API 키를 발급해 앱 `.env`에 넣는다.

```bash
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=http://127.0.0.1:3100
```

위 주소는 backend를 호스트에서 직접 실행할 때만 맞다. backend를 Docker(`docker-compose.yml`)로 실행하면 컨테이너 안의 `127.0.0.1`은 backend 자신이고, Langfuse 포트는 호스트 loopback에만 열려 있어 닿지 않는다. 이때는 backend 컨테이너를 Langfuse 네트워크에 붙이고 서비스 이름으로 접근한다.

```bash
docker network connect kbo-llmops-langfuse_default <backend 컨테이너 이름>
# 앱 .env
LANGFUSE_HOST=http://langfuse-web:3000
```

세 값이 모두 있을 때만 추적이 켜진다. 없으면 기존과 동일하게 동작하며 `trace_id`도 저장하지 않는다.

## 끄기

```bash
docker compose -f docker-compose.langfuse.yml --env-file .env.langfuse down
```

볼륨까지 지우려면 `down -v`(로컬 추적 데이터 삭제).

## 개인정보

질문·답변 원문이 로컬 Langfuse에 저장될 수 있다. 공용/클라우드로 보내지 말고, 로컬 인스턴스와 접근 권한을 제한한다. 피드백 레코드에는 기존처럼 private 프롬프트·도구 인자를 넣지 않으며 `trace_id`만 메타데이터에 추가한다.

## 개인정보 자동 라벨링

대화의 질문·답변에 개인정보가 있는지 규칙과 로컬 모델로 판정해 Langfuse score `pii_status`(없음/가림/확인 필요)로 남긴다. 찾은 값은 저장하지 않고 comment에는 종류별 개수만 넣는다. LLMOps "사용자 대화" 목록과 상세에 라벨이 작게 보이고, 라벨이 없으면 아무것도 표시하지 않는다.

### 라벨러 실행

```bash
python3 -m venv tools/pii-labeler/.venv
tools/pii-labeler/.venv/bin/pip install -r tools/pii-labeler/requirements.txt
tools/pii-labeler/.venv/bin/python tools/pii-labeler/server.py
```

torch/transformers는 `backend/requirements.txt`에 넣지 않는다. 첫 실행 때 공개 모델 `Prakani-Harness/privacy-filter-korean`(Apache-2.0)을 revision `e3706081aa61d8e49db75cd3f733bfa1ea074eb3`로 고정해 내려받는다. 앱 `.env`에 `LLMOPS_PII_URL=http://127.0.0.1:8765`를 넣는다. 원문을 보내므로 https나 사설·로컬 주소만 받고, 그 밖의 주소나 잘못 적은 주소로는 보내지 않는다(규칙만 쓰되, 값이 있으므로 화면의 데이터셋 저장은 거절한다). 호출 제한 시간은 10초에 글 1,000자마다 1초를 더하며 45초까지다.

backend가 Docker면 컨테이너의 `127.0.0.1`은 호스트가 아니다. 라벨러를 `PII_HOST=0.0.0.0`로 띄우고 `LLMOPS_PII_URL=http://host.docker.internal:8765`를 쓸 수 있지만, 라벨러에는 인증이 없으므로 외부에 열지 않는다.

| 환경변수 | 읽는 곳 | 뜻 |
|---|---|---|
| `LLMOPS_PII_URL` | backend | 라벨러 주소. 비우면 규칙만 쓰고 상태는 "확인 필요" |
| `PII_MODEL`, `PII_REVISION` | 라벨러 | 다른 모델·revision |
| `PII_HOST`, `PII_PORT` | 라벨러 | 기본 `127.0.0.1`, `8765` |

### 라벨 붙이기

```bash
cd backend
python manage.py label_pii --days 1 --limit 50 --dry-run
python manage.py label_pii --days 1 --limit 50
```

score id가 `pii-status-<trace_id>`로 고정이라 다시 돌려도 중복되지 않는다. 라벨러에 연결할 수 없으면 아무것도 쓰지 않고 이유를 알린다. 도중에 모델 호출이 실패하거나, 대화를 읽지 못하거나, 글이 라벨러 상한 20,000자를 넘는 대화는 건너뛰고 이유별 개수를 알린다. 자동 일정은 넣지 않았다.

### 자동과 사람의 역할

- 자동: 이메일·전화(점으로 나눈 번호 포함)·주민등록번호(외국인등록번호 포함)·카드(Luhn 확인)·차량번호·자주 붙여 넣는 비밀키는 규칙으로, 이름·주소·계좌번호·링크는 모델로 가린다. 모델이 조각낸 구간은 같은 종류가 붙어 있거나 사이가 공백·쉼표뿐이면 하나로 잇는다. 계좌번호는 이어진 숫자가 8자리 미만이면 가리지 않는다(승패 기록 오탐).
- 야구 예외: DB의 선수·구장 이름, 구장 주소("서울 송파구 …"처럼 줄인 형태 포함), "문학구장" 같은 앱의 구장 별칭 안에 든 부분은 모델이 어떤 종류로 보든 가리지 않고 `kept`로 표시한다. 그보다 긴 부분은 가린다. 날짜는 경기 날짜와 구분할 수 없어 가리지 않고 표시만 한다.
- 사람: "확인 필요"인 대화는 직접 본다. 모델 꺼짐·실패, 공개 이름이 있음, 점수가 낮음, 사람을 가리키는 말(이름은, 성함, 저는 …이고, 친구, 받는 사람, 예금주 등)이 있는데 가린 이름이 없음, 건강 관련 말(당뇨, 임신, 장애, 수술, 복용 등)이 있음, 생일·생년월일·태어난 날을 말하면서 날짜가 있을 때다.

### 대화를 데이터셋에 추가

"사용자 대화" 상세나 "평가 > 검수"의 "데이터셋에 추가"를 누르면 질문과 앞 대화(최근 4개)를 가린 글과 표시 위치, 분류 모델 판정을 미리 보여 준다. 20,000자를 넘는 글은 잘린 번호 조각이 남지 않게 잘라 보여 주고 "확인 필요"로 남긴다. 원문은 보내지 않는다. 사람이 글을 고치고 정답을 확인한 뒤 "개인정보가 남아 있지 않은지 확인했어요"를 체크해야 저장된다(서버도 검사). 저장할 때 받은 글을 다시 한 번 가리며, `LLMOPS_PII_URL` 값이 있는데 라벨러 응답이 없으면(주소를 잘못 적은 경우 포함) 저장하지 않고 503으로 알린다.

- 용도: 분류 모델용(`kbo-user-classifier`, 정답은 `evaluation/seed.json`과 같은 `guard`·`capabilities`·`course_request`), 답변용(`kbo-user-answer`, 정답은 필수 포함 내용). 기존 평가 문항 파일과 섞지 않는다.
- 구분: 학습용/시험용. metadata에 구분·개인정보 라벨·종류별 개수·검토자 해시·대화 번호·분류 판정을 고쳤는지를 남긴다. 같은 대화를 다시 저장하면 덮어쓴다.
- 분류 모델용 데이터셋은 답변 실험 대상이 아니다.
- API: `POST /api/admin/llmops/evals/dataset-items/preview/` `{trace_id}`, `POST /api/admin/llmops/evals/dataset-items/` `{trace_id, purpose, split, question, history, expected, pii_confirmed}`.

### 한계

- 규칙과 모델 모두 이름·주소 등을 놓칠 수 있다. 익명화를 보장하지 않는다.
- 선수·구장 이름과 같은 일반인 이름은 `kept`로 남고 "확인 필요"가 된다. 선수 이름이 더 긴 일반인 이름의 일부면 그 부분은 남는다.
- 선수 명단(`Player`)이 비어 있으면 야구 예외에서 선수 이름이 빠져 선수 이름도 가려진다. `label_pii` 출력과 데이터셋 미리보기가 "선수 명단이 비어 있어 선수 이름도 가려져요"라고 알린다.
- 모델이 이름을 통째로 놓칠 수 있다. 단서가 있으면 "확인 필요"로만 알린다(이름을 추측해 가리지 않는다).
- 건강 정보는 가리지 않는다. 모델에 그 종류가 없어 관련 말이 있으면 "확인 필요"로만 알린다.
- 한국어 모델에는 비밀값 라벨이 없어, 비밀값은 규칙에 있는 키 모양만 가린다.
- 구장 대표전화처럼 공개된 번호도 전화번호로 가린다.
- Langfuse 원본 추적은 이메일·전화·주민등록번호만 가린다. 라벨러는 원본 추적을 바꾸지 않는다.

추후: 쌓인 데이터로 해당 모델을 파인튜닝해 고도화할 예정.

## 에이전트 탭과 질문 분류 탭

두 탭은 선택한 기간의 추적을 조회만 하며 모델을 부르지 않는다. "에이전트"(`GET /api/admin/llmops/agents/?from&to`)는 에이전트별 사용, "질문 분류"(`GET /api/admin/llmops/classifier/?from&to`)는 분류 모델 사용과 정답률이다.

### 에이전트

- 7개 에이전트를 모두 나열하고 안 쓰인 것은 0으로 흐리게 보인다. 고른 에이전트는 주소 `agent=` 에 남고, 기본은 비용이 가장 큰 에이전트다.
- 총괄은 모델 호출 1번, 하위 에이전트는 실행 1번이 단위라 숫자에 "모델 호출 29"·"실행 2"처럼 붙여 적고, 횟수·응답 시간을 서로 비교하지 않는다. 캐시 적중률은 토큰 합 기준.
- 날짜별 호출·비용은 KST 날짜다. 하위 에이전트의 비용은 그 실행이 시작한 날에 센다.
- 최근 대화 5개의 걸린 시간은 그 대화에서 그 에이전트가 쓴 시간이다(동시에 돈 실행의 겹친 시간은 한 번).
- 프롬프트는 `frontend/lib/tool-labels.ts` 의 `AGENT_PROMPTS`·`PROMPT_LABELS` 로 묶는다.
- 캐시 절감액(추정)은 "개요" 탭의 캐시 적중률 옆에 있다: 호출마다 (캐시 읽기+저장 토큰) × 일반 입력 단가 − 캐시 비용. 단가는 추적의 입력 비용/토큰(없으면 같은 모델의 다른 호출)에서만 구하고, 못 구한 호출은 빼고 개수를 알린다.

### 질문 분류

- 실행 수·응답 시간은 `TypeSafeClassifier` 관측, 허용·거절·질문 종류·코스 요청은 `jev_decision`. 분류 모델 비용은 추적에 없어 "기록 안 됨".
- 판정이 애매한 질문: 허용 확률이나 질문 종류 점수가 선택 기준 0.5에서 0.1 안쪽인 대화 최대 20개. 거절한 대화는 허용 확률만 본다(그때는 질문 종류를 고르지 않는다).

### 정답률 가져오기

평가 실행은 유료라 화면에 버튼이 없다. `backend/llm/v2/evaluation/README.md`대로 돌린 `run.py jev` 결과 파일을 한꺼번에 가져온다(한 번에 5문항이라 여러 개).

```bash
cd backend && python manage.py import_eval_scores --input /path/jev-1.json /path/jev-2.json
```

같은 문항은 성공한 실행 중 가장 최근 것을 쓰고, 다시 가져오면 저장된 점수를 통째로 바꾼다. 정답 문항에 없는 id가 있으면 거절한다. 저장된 것보다 채점 문항이 적거나 측정일이 오래되면 멈추며, 그래도 덮어쓰려면 `--force`를 붙인다. 측정일은 파일 수정 시각이니 옮길 때 유지한다(`cp -p`).

## 평가 후보 내보내기

👎만 JSONL로 쓴다. 각 줄 `"status": "needs-review"`. 골든/평가 정답 파일에 자동으로 넣지 않는다.

```bash
cd backend && python manage.py export_feedback_candidates --output /tmp/feedback-candidates.jsonl
```

## 2차 루프: 사람 검수 큐 → 검수 데이터셋

추적된 v2 턴에는 채팅 세션 UUID가 `session_id`, 회원/게스트는 해시된 `user_id`(`member:`/`guest:`), tag `chain:v2`가 붙는다. 원본 회원 id·guest_id·이메일은 보내지 않는다.

1. 👎와 `trace_id`가 있는 피드백만 어노테이션 큐로 보낸다. 큐가 없으면 score config `review_verdict`(`correct`/`incorrect`/`unsafe`)와 함께 만든다. 이미 들어간 trace는 다시 넣지 않는다.

```bash
cd backend
python manage.py queue_feedback_reviews --dry-run
python manage.py queue_feedback_reviews
# 큐 이름 변경: --queue feedback-review
```

2. 검수는 Langfuse UI의 어노테이션 큐나 관리자 화면 "평가 > 검수"에서 사람이 한다. 앱이나 명령이 답을 채점하거나 정답을 만들지 않는다. 화면에서 연 항목은 600초 동안 그 관리자만 판정할 수 있고, 판정한 관리자는 완료한 판정을 바꿀 수 있다(`POST …/review/`에 `"change": true`, 감사 기록). 판단이 어려운 항목은 "건너뛰기"(`DELETE …/evals/queue/{id}/`)로 판정 없이 넘기며, 항목은 대기열에 남고 그 관리자의 잠금만 풀린다.

3. 사람이 `review_verdict`를 매긴 trace만 데이터셋에 넣는다. input은 개인정보를 가린 질문, metadata는 verdict·reason·trace_id·version과 개인정보 라벨·종류별 개수다. `expected_output`은 넣지 않는다. item id는 trace_id 기반이라 재실행해도 같은 항목을 upsert한다. 검수 안 된 항목은 넣지 않는다. 질문에 개인정보가 남아 있지 않은지 확인한 뒤 `--pii-confirmed`를 붙여야 저장한다(없으면 아무것도 쓰지 않는다). 라벨러 응답이 없는 대화는 저장하지 않고 건너뛰며 그 개수를 알린다(이미 가려 저장한 항목은 그대로 둔다).

```bash
cd backend && python manage.py sync_review_dataset --pii-confirmed
# 이름 변경: --queue feedback-review --dataset kbo-feedback-reviewed
```

수정 전후 실험(`run_experiment`)과 LLM 채점은 크레딧 충전 후 다음 단계다.

실험·judge 주의: 실험은 외부 API(검색·지도 등 도구)를 **실제 호출함(비용·쿼터)**. 공유 증거 캐시(`evidence_memory`)는 읽기만 하고 쓰지 않는다. 비용은 `llmops_budget`의 `experiment`/`judge` 일 상한으로 예약·정산하며, 단가를 모르는 모델은 비용을 `None`으로 표시한다. 채점은 앞 대화를 함께 보고, 실험은 답변용 데이터셋의 필수 포함 내용도 본다. 점수는 judge(`LLMOPS_JUDGE_ENABLED`)가 켜져야 생기고, 없으면 `llmops_experiment`는 exit 2(평가 불가)로 끝난다. 기준선은 로컬 기록이 없으면 Langfuse experiments `list_items`에서 읽는다.

## 자동 추가와 JEV 선별

`python manage.py llmops_auto_queue [--dry-run]`는 최근 7일 대화를 검수 큐 `feedback-review`에 넣는다. 규칙은 평가 > 검수의 "자동 추가"에서 켜고 끈다. 아쉬워요·답변 거절·오류·느린 응답은 기본 켜짐, **JEV 선별**(`jev_pick`)은 기본 꺼짐이다(저장된 설정에 키가 없어도 꺼짐). 선별을 켜도 앞 네 규칙의 결과는 같고, 꺼져 있거나 `--dry-run`이면 모델 호출은 0회다.

### JEV 선별

네 규칙에 걸리지 않은 대화를 JEV(`jev-1.13`)에 예/아니오 3문항으로 묻고 하나라도 예(0.5 이상)면 큐에 넣는다. 데이터셋에 넣을지는 계속 사람이 정한다.

| 저장 이름 | 묻는 것 | 화면 |
|---|---|---|
| `missing_info` | 답이 질문에서 물은 것을 빠뜨렸는가 | 답에서 빠진 내용 |
| `missing_capability` | 필요한 기능이 선택되지 않은 것으로 보이는가 | 필요한 기능 미선택 |
| `unanswered` | 서비스 범위의 질문인데 답하지 못했는가 | 답하지 못함 |

- 순서: 규칙에 걸린 대화(샘플에서 빠진 것 포함), 큐에 있는 대화, 이미 물어본 대화, 아직 끝나지 않은 turn을 빼고 최신부터 묻는다. 질문·답 전문을 개인정보 라벨링으로 가리고, 라벨러 모델이 응답하지 않으면 보내지 않는다. 질문이나 답이 하나라도 "확인 필요"(가리지 않은 건강 정보, 확신이 낮게 가린 값, 가리지 않고 남긴 선수·구장 이름 등)여도 보내지 않으며, `pii_skipped`로 세고(연속 실패에는 넣지 않음) 표시를 남겨 다시 처리하지 않는다. 가린 글, 선택된 기능 이름, 기능 설명만 보낸다(앞 대화는 보내지 않는다).
- 결과는 Langfuse score `jev_pick`(값 `picked`/`check`/`none`, comment는 기준 이름뿐)으로 남는다. 물어본 표시는 앱 DB(`LlmopsEvalConfig`, key `jev_pick:<해시>`, 값은 trace id)에 호출 전에 만들어, 겹친 실행이나 score 조회 지연에도 한 번만 묻는다. 호출·응답·저장이 실패하면 지우고 다음 실행에서 다시 묻는다. 중단된 실행의 표시는 10분 뒤에 다시 묻는다. 질문이 비어 있는 대화는 묻지 않고 표시만 남겨 다시 조회하지 않는다.
- 필요: Langfuse, `OPENROUTER_API_KEY`, `LLMOPS_PII_URL`(라벨러). 키나 라벨러가 없으면 호출 없이 멈추고 이유를 출력한다.
- 출력: `jev_pick asked N picked N checked N pii_skipped N errors N stopped <limit|budget|pii|no_key|errors|None>`.

| 환경 변수 | 기본(에이전트 제안, 확정 전) | 뜻 |
|---|---|---|
| `LLMOPS_JEV_PICK_LIMIT` | 20 | 한 번 실행에서 묻는 수 |
| `LLMOPS_JEV_PICK_DAILY_BUDGET` | 0.05 | 하루 USD. 호출 전 $0.002를 예약하고 사용량으로 정산한다. 실패하거나 사용량이 없으면 예약액을 쓴 것으로 센다 |

연달아 3번 실패해도 그 실행을 멈춘다.

**놓친 것 확인.** JEV가 고르지 않은 대화의 일부(`sample_rate`, 기본 10%)를 무작위로 함께 큐에 넣는다. 검수 화면은 "JEV 선별: 이유"와 "무작위 확인 (JEV 미선택)"을 구분하고, 최근 30일 확인 대상 중 검수에서 "맞음"이 아닌 수를 "놓침"으로 보여 준다. 비율은 `POST /api/admin/llmops/evals/rules/`의 `{"rules": {"jev_pick": {"sample_rate": 0.2}}}`로 바꾼다.

**평가.** 가짜 대화 24건(`backend/llm/v2/evaluation/jev_pick.json`, 골라야 할 것 12건)으로 고른 비율(골라야 할 것 중 고른 몫)과 잘못 고른 비율(고른 것 중 잘못 고른 몫, 고르면 안 되는 것 중 고른 몫)을 잰다. 합격선은 정하지 않았다. 유료 실행(아직 실행하지 않음, 사용자 결정):

```bash
python backend/llm/v2/evaluation/run.py jev-pick --credentials <.env> --output <새 파일>.json
```

JEV 24회, 재시도 없음. 호출당 입력 약 2,400토큰(cl100k로 센 값, JEV 토크나이저는 다를 수 있음) × 24 ≈ 56,000토큰 × $0.042/1M(2026-10-05 확인 가격, 출력 무료) ≈ **$0.002**, 1자를 2토큰으로 잡아도 $0.01 미만이다.

한계:
- 가짜 대화 24건은 작고 만든 사람이 정답을 정했다. 실제 선별 품질은 재지 않았다(not_measured).
- 앞 대화를 보내지 않아, 이어 묻는 짧은 질문은 잘못 판단할 수 있다.
- 검수자는 무작위 확인임을 알고 판정한다(눈가림 아님). "맞음"이 아닌 이유가 세 기준 밖이어도 놓침으로 센다.
- 물어본 표시는 지우지 않아 쌓인다. 최근 7일 밖 대화는 묻지 않는다.
- 최신부터 묻고 3번 연달아 실패하면 멈춘다. 늘 실패하는 대화가 최신에 몰리면 그 뒤 대화는 새 대화에 밀려 한동안 묻지 못할 수 있다.
- 한 실행이 10분 넘게 멈춰 있으면 다른 실행이 "묻는 중" 표시를 지우고 같은 대화를 다시 물어, 두 번 물을 수 있다.
- "확인 필요" 대화는 빠진다. 라벨러가 선수·구장 이름을 사람 이름이나 주소로 잡아도 "확인 필요"라서, 야구 대화가 많이 빠질 수 있다(비율은 재지 않았다).
- Langfuse score 조회는 약 1초 늦다. 큐에 넣은 직후 항목을 열면 선별 이유·무작위 확인 표시가 안 보일 수 있고, 다시 열면 보인다.

## 질문 분류 문구 개선(GEPA)

검수해 저장한 대화(`kbo-user-classifier`)의 학습용으로 분류 모델의 기능별 기준(`CAPABILITY_INSTRUCTIONS`)을 GEPA가 다시 쓰고, 시험용에서 현재 문구와 비교해 파일로 내보낸다. 코드·Langfuse 프롬프트에는 적용하지 않는다. 개발 머신에서 손으로 돌리는 명령이라 gepa는 운영 `requirements.txt`에 없다.

```bash
pip install -r backend/llm/v2/evaluation/requirements-gepa.txt
cd backend
python manage.py llmops_gepa                     # dry-run: 문항 수·출처·예상 호출 수·비용. 모델을 부르지 않는다
python manage.py llmops_gepa --run --max-cost 1 --output /tmp/gepa-result.json   # 유료
```

Langfuse 설정(`LANGFUSE_*`)이 필요하고 `--run`에는 `OPENROUTER_API_KEY`(분류 jev-1.13), `OPENAI_API_KEY`(문구를 고치는 gpt-6-luna)가 더 필요하다. `--dataset 이름`은 다른 데이터셋을, `--input 문항.json`(데이터셋 문항 모양 `id`·`input`·`expected_output`·`metadata`의 배열, `metadata.split`은 `train`/`test`)은 Langfuse 대신 파일을 읽는다.

- 문항: 보관한 것은 뺀다. 출처는 `metadata.source`가 `user-review`면 실제 대화, `synthetic`이면 새로 만든 질문, 없으면 "미상".
- 모델을 부르지 않고 끝나는 경우: 학습용·시험용이 각 60개 미만(사용자 미확정, 이슈 추천값. `--min-train`·`--min-test`), 학습용과 시험용에 같거나 비슷한 질문이 있음(공백·문장부호를 뺀 글자 유사도 0.8 이상. 뜻만 같은 다른 표현은 못 잡는다. 질문끼리만이 아니라 한쪽 질문과 다른 쪽 앞 대화의 사람 발화도 비교하며, "네"·"고마워"처럼 앞 대화끼리만 겹치는 것은 막지 않는다), 이미 비교에 쓴 시험 문항이 있음.
- 개선: 학습용을 비슷한 질문 묶음(앞 대화로 이어진 문항 포함) 단위로 개선용·선택용 반씩 나눈다(같은 문항이면 같은 분할). 개선용에서 틀린 기능의 문구만 고치고 선택용의 질문 종류 완전 일치 점수로 고른다. 선택용을 다 맞히면 멈춘다. 호출 수는 `--max-metric-calls`(기본 선택용 수 × 20). 시험용이 개선 과정에 들어가면 실패한다.
- 분류 호출은 운영과 같은 `classify()`다(같은 모델·선택 기준 0.5·허용/거절과 코스 요청 문구). 데이터셋에 화면 정보가 없어 화면 정보 없이 판정한다. 채점은 `classify()` 결과를 정답과 바로 비교한다(`llm/v2/evaluation/run.py`와 같음). 운영에서는 코드가 코스 요청에 `day_plan`을 덧붙이므로, 운영에서는 채워지는 것이 누락으로 세어질 수 있다.
- 비교: 새 문구가 현재와 다를 때만 시험용을 읽는다. 각 3회, 완전 일치·빠뜨린 기능·더 고른 기능·허용/거절·코스 요청·실패의 중앙값을 전체와 출처별로 적는다.
- 비용: `--max-cost`는 개선과 비교를 합친 상한이고 비교 몫을 먼저 남겨 둔다. 부르기 전에 추정(글자 1개=1토큰)을 더해 넘으면 부르지 않는다. 적히는 비용은 응답의 토큰 수 × 단가 계산값이라 청구액과 다를 수 있다. 한계: 실제 토큰이 추정보다 많으면 마지막 호출만큼 상한을 넘을 수 있다.
- 상태: `ok`·`no_change`는 정상 종료, `cost_cap`·`partial_failure`·`aborted`(호출이 5번 연속 실패. 그 뒤로는 모델을 부르지 않는다)·`test_used`(그사이 다른 실행이 같은 시험 문항을 기록해 비교하지 않음)는 결과 파일을 쓰고 오류로 끝난다.
- 시험 문항 기록: 비교를 시작하면 `backend/llm/v2/evaluation/gepa_used_test.json`(`--ledger`)에 id와 질문 해시를 남기고, 다음부터 그 문항을 시험용으로 받지 않는다(학습용으로는 쓸 수 있다). 기록은 쓰기 직전에 다시 읽어 합치며 질문 원문은 저장하지 않는다. 유료 실행 뒤 이 파일을 커밋한다. 한계: 표현을 조금 바꾼 사용한 시험 문항은 해시로 못 잡는다.
- Langfuse: Langfuse에서 읽은 문항이면 비교를 실험 `<데이터셋>:gepa-current:<시각>`·`<데이터셋>:gepa-new:<시각>` 두 개로 남긴다(문항별 `experiment_score` = 3회 중 완전 일치 비율). Langfuse 실험 화면이나 `GET /api/admin/llmops/evals/experiments/compare/?baseline=…&candidate=…`로 본다. LLMOps "실험" 탭의 선택 목록에는 그 화면에서 돌린 실험만 나온다.
- 적용: 결과 파일의 `optimization.changed` 기능을 검토해 `backend/llm/v2/middleware/jev_guidelines.py`의 문구를 PR로 고치고 [평가](../backend/llm/v2/evaluation/README.md)를 돌린다.

## 알림 탭

"알림" 탭(`/admin/llmops/ops`)은 이상 감지, 알림 규칙, 발송 이력만 둔다. 이상 감지의 "평소 대비(배)"는 직전 7일 중앙값의 몇 배부터 이상으로 칠지다. 아쉬워요·답변 거절·오류 질문의 "문제 질문 묶음"은 "사용자 대화" 탭에 접혀 있고, "새로 묶기"로 다시 계산한다.

### 알림 규칙

기준값은 화면에서 비율 지표(오류율·아쉬워요 비율·답변 거절률)는 %, 느린 응답은 초, 시간당 비용은 $로 넣는다. API와 저장 값은 0~1·ms·USD 그대로다. 비율 지표의 기준값이 0 이상 1 미만이 아니면 저장을 거절한다. 이미 1 이상으로 저장된 규칙은 그대로 읽히고, 지표와 기준값을 바꾸지 않으면 이름 변경과 끄기는 저장된다. 발송 이력이 있는 규칙은 지표를 바꿀 수 없으니 새 규칙을 만든다. 웹훅 문장도 화면과 같은 이름과 단위로 보낸다.

## 프롬프트 관리

시스템 프롬프트는 코드 상수(fallback)를 유지한 채 Langfuse 이름 `kbo/<역할>`의 `production` 라벨을 읽는다. 키 없음·조회 실패·SDK fallback이면 코드 문자열을 그대로 쓰므로 답변 동작은 바뀌지 않는다. `kbo/club`의 `{today}`, `kbo/nearby`의 `{kinds}`/`{kind_label}`만 Langfuse 템플릿 `{{var}}`로 저장하고, 렌더 결과는 기존 `.format`/`.replace`와 같다.

```bash
cd backend
python manage.py sync_prompts --dry-run
python manage.py sync_prompts --label production
```

`--dry-run`은 올리거나 새 버전을 만들 이름만 출력한다. 저장된 최신 내용이 코드 fallback과 같으면 새 버전을 만들지 않는다. `--label`은 그 라벨만 붙인다. 이미 어떤 버전에 `production`이 있으면 이후 업로드는 `production`을 옮기지 않는다. 첫 업로드 때만 `production`이 붙는다. 롤백은 Langfuse UI에서 이전 버전에 `production`을 다시 붙인다. 런타임 캐시는 60초다.

generation에는 역할 프롬프트 객체를 `langfuse_prompt` metadata로 넘겨 이름·버전을 연결한다. 한 호출에 공통 규칙과 역할 규칙이 같이 들어가도 generation에는 역할 프롬프트 하나를 연결한다.

프롬프트 목록의 호출·비용·아쉬워요는 `catalog` API가 돌려주는 `from`~`to`(기본 최근 7일) 기준이고, 화면에 그 기간을 적는다.

## 꺼져 있는 기능 켜기

화면에 "꺼져 있어요"라고 나오는 기능은 backend 환경 변수로 켠다. 셋 다 기본은 꺼짐이고 모델 비용이 든다. JEV 선별은 환경 변수가 아니라 평가 > 검수의 "자동 추가"에서 켠다([위](#자동-추가와-jev-선별)).

| 기능 | 환경 변수 |
|---|---|
| 평가 > 실험 | `LLMOPS_EXPERIMENT_ENABLED=1`, `LLMOPS_EXPERIMENT_DAILY_BUDGET`(하루 상한 USD, 0이면 실행이 거절됨) |
| 평가 > 자동 채점 | `LLMOPS_JUDGE_ENABLED=1`, `LLMOPS_JUDGE_SAMPLE_RATE`(0~1, 0이면 채점할 대화가 없음), `LLMOPS_JUDGE_DAILY_BUDGET`(하루 상한 USD, 0이면 채점이 거절됨) |
| 프롬프트 시험 | `LLMOPS_PLAYGROUND_ENABLED=1`, `LLMOPS_PLAYGROUND_DAILY_USD`(하루 상한 USD, 0보다 커야 실행됨) |

## 컨텍스트 추적 범위

CallbackHandler가 generation 입력(실제 메시지)과 tool 인자·결과를 남긴다. RAG 검색(`club.retrieval.search`, `knowledge.search_kbo_rows`, `knowledge.retrieve_venue`, `place_rag.search`)과 하이라이트 검색(`highlight.search_scenes`, `highlight.search_rag`)은 retriever span에 질의와 문서/장면 id·점수·앞부분을 남긴다. span 출력은 2,000자로 자른다. 회원 이메일·전화는 넣지 않는다. 키가 없으면 span은 no-op이다.

OpenAI 프롬프트 캐시 적중은 기존 CallbackHandler가 `usageDetails`의 `input_cache_read`·`input_cache_creation`으로 넣는다.

### 질문 사이 Prompt Cache 비교(#17)

`PROMPT_CACHE_STABLE_PREFIX=true`면(B) 메인 에이전트가 도구 정의 전체와 고정된 시스템 프롬프트를 보내고, 이번에 쓸 도구는 `allowed_tools`로 제한한다. 시각과 화면 정보는 질문 뒤에 붙는다. 기본은 꺼짐(A, 현재 방식)이다. 효과는 아직 재지 않았고, 잰 뒤 한쪽 코드와 아래 명령을 지운다.

```bash
docker compose exec -T backend python manage.py prompt_cache_ab                       # 호출 수와 예상 비용만 출력(기본)
docker compose exec -T backend python manage.py prompt_cache_ab --live --max-usd 0.5  # 실제 모델 호출(비용 발생), 어림 상한에서 멈춤
docker compose exec -T backend python manage.py prompt_cache_ab --read <실행 이름>     # Langfuse 기록으로 같은 표 출력
```

- 실행 이름이 Langfuse 세션이고, trace 태그는 `arm:A|B`, `repeat:n`, `scenario:followup|mixed|course`다. A/B는 명령이 직접 바꾸므로 환경 변수를 넣지 않는다. 코스 문항은 장소 판정 캐시 비용이 먼저 도는 방식에만 들 수 있어 `course`로 따로 본다.
- 비용과 입력 토큰은 LLM 호출만 더한다. JEV 판정과 임베딩은 들어가지 않는다. 실패한 질문은 기록된 값이 있으면 더하고, 없으면 0이 아니라 "모름"으로 표시한다.
- `--max-usd`는 하드 캡이 아닌 어림 상한이다. 쓴 금액에 다음 질문의 예약액(추정 최대와 지금까지 질문 하나에 쓴 최대 중 큰 값)을 더해 넘으면 멈추며, 마지막 질문과 하위 에이전트 호출만큼 넘을 수 있다.
- 도구 정확도는 실행 직후 표와 `backend/artifacts/chat_eval/<실행 이름>.jsonl`에 있고 `--read` 표에는 없다. 거절되거나 오류로 끝난 도구 호출은 정확도에서 빼고 따로 센다. 답변과 호출별 상태는 이 파일에만 있다.
- 질문을 연달아 보내므로 캐시가 살아 있을 때의 결과다. 질문이 뜸한 서비스에서는 절감이 더 작을 수 있다.
