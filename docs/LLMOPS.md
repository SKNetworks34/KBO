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

## 평가 후보 내보내기

👎만 JSONL로 쓴다. 각 줄 `"status": "needs-review"`. 골든/평가 정답 파일에 자동으로 넣지 않는다.

```bash
cd backend && python manage.py export_feedback_candidates --output /tmp/feedback-candidates.jsonl
```
