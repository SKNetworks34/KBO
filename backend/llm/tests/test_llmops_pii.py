"""개인정보 라벨링: 규칙·모델 결과 합치기, 실패는 "확인 필요", 라벨 명령 멱등, 라벨러 서버(가짜 모델, 내려받기 없음)."""
import importlib.util
import json
import os
import re
import threading
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from baseball.models import Player, Stadium, Team
from llm.service import langfuse_admin, langfuse_tracing, llmops_eval, llmops_pii

MODEL_ENV = {"LLMOPS_PII_URL": "http://127.0.0.1:8765"}
LANGFUSE_ENV = {"LANGFUSE_PUBLIC_KEY": "pk-test", "LANGFUSE_SECRET_KEY": "sk-test", "LANGFUSE_HOST": "http://127.0.0.1:3100"}
SERVER_PY = Path(__file__).resolve().parents[3] / "tools" / "pii-labeler" / "server.py"


def fake_model(found):
    """found: {글 조각: (모델 라벨, 점수)}. 보이는 위치를 모두 돌려주는 가짜 라벨러."""
    def post(url, json=None, **kwargs):
        results = [[{"start": m.start(), "end": m.end(), "label": label, "score": score}
                    for needle, (label, score) in found.items() for m in re.finditer(re.escape(needle), text)]
                   for text in json["texts"]]
        return httpx.Response(200, json={"results": results}, request=httpx.Request("POST", url))
    return post


def fragments(cases):
    """실제 모델 시험의 조각난 결과를 그대로 돌려주는 가짜 라벨러. {문장: [(조각, 라벨), ...]}."""
    def post(url, json=None, **kwargs):
        results = []
        for text in json["texts"]:
            cursor, rows = 0, []
            for piece, label in cases[text]:
                start = text.index(piece, cursor)
                cursor = start + len(piece)
                rows.append({"start": start, "end": cursor, "label": label, "score": 0.99})
            results.append(rows)
        return httpx.Response(200, json={"results": results}, request=httpx.Request("POST", url))
    return post


PERSON, ADDRESS, ACCOUNT = "private_person", "private_address", "account_number"
# 공개 모델(revision e3706081)로 지어낸 문장을 돌린 실제 결과: (문장, 모델 조각, 기대 글, 기대 상태). 값은 모두 가짜다.
REAL_MODEL_CASES = [
    ("제 이름은 박서준인데 잠실 1루 응원석 추천해줘", [(" 박서", PERSON), ("준", PERSON)],
     "제 이름은 [이름]인데 잠실 1루 응원석 추천해줘", "masked"),
    ("저는 이하늘이고요 번호는 010-1234-5678이에요. 표 양도 문의드려요",
     [("010-1234-567", "private_phone"), ("8", "private_phone")],
     "저는 이하늘이고요 번호는 [전화번호]이에요. 표 양도 문의드려요", "check"),  # 이름은 모델이 놓쳤다
    ("서울 마포구 월드컵북로 12길 34, 502호에서 고척돔 가는 법 알려줘",
     [("서울 마포", ADDRESS), ("구", ADDRESS), (" 월드컵북로 12길 ", ADDRESS), ("34", ADDRESS), (",", ADDRESS),
      ("502", ADDRESS), ("호", ADDRESS)], "[주소]에서 고척돔 가는 법 알려줘", "masked"),
    ("우리집은 수원시 팔달구 인계동 삼성아파트 103동 1201호야 케이티위즈파크까지 얼마나 걸려?",
     [(" 수원", ADDRESS), ("시", ADDRESS), (" 팔달", ADDRESS), ("구", ADDRESS), (" 인계", ADDRESS), ("동", ADDRESS),
      (" 삼성아파트 103동 1201", ADDRESS), ("호", ADDRESS)],
     "우리집은 [주소]야 케이티위즈파크까지 얼마나 걸려?", "masked"),
    ("환불은 국민은행 123456-04-567890 최민지로 보내주세요",
     [(" 국민은행 123456-04-567", ACCOUNT), ("890", ACCOUNT), (" 최민", PERSON), ("지", PERSON)],
     "환불은 [계좌번호] [이름]로 보내주세요", "masked"),
    ("minji.test@example.com으로 코스 보내줄 수 있어?",
     [("minji.test@example", "private_email"), (".com", "private_email")], "[이메일]으로 코스 보내줄 수 있어?", "masked"),
    ("친구 정다은이랑 둘이 사직 가는데 맛집 알려줘", [], "친구 정다은이랑 둘이 사직 가는데 맛집 알려줘", "check"),
    ("김도영 홈런 영상 보여줘", [("김도", PERSON), ("영", PERSON)], "김도영 홈런 영상 보여줘", "check"),
    ("양현종이랑 류현진 중에 누가 삼진 더 많아?",
     [("양현", PERSON), ("종", PERSON), ("류현", ADDRESS), ("진", ADDRESS)],
     "양현종이랑 류현진 중에 누가 삼진 더 많아?", "check"),
    ("잠실야구장 주소가 서울 송파구 올림픽로 25 맞아?",
     [(" 서울", ADDRESS), (" 송파", ADDRESS), ("구", ADDRESS), (" 올림픽로 ", ADDRESS), ("25", ADDRESS)],
     "잠실야구장 주소가 서울 송파구 올림픽로 25 맞아?", "check"),
    ("오늘 LG 순위 몇 위야?", [], "오늘 LG 순위 몇 위야?", "none"),
    ("9월 12일 잠실 경기 어디랑 해?", [], "9월 12일 잠실 경기 어디랑 해?", "none"),
    ("파울볼 맞아서 다쳤는데 저 당뇨도 있어요 의무실 어디예요?", [],
     "파울볼 맞아서 다쳤는데 저 당뇨도 있어요 의무실 어디예요?", "check"),
    ("엄마 성함이 한영숙이신데 휠체어석 예매 가능해?", [(" 한영", PERSON), ("숙", PERSON)],
     "엄마 성함이 [이름]이신데 휠체어석 예매 가능해?", "masked"),
    ("차 번호 12가 3456인데 문학구장 주차 등록 돼?", [("12가 345", ACCOUNT), ("6", ACCOUNT), (" 문", PERSON)],
     "차 번호 [차량번호]인데 문학구장 주차 등록 돼?", "check"),
    ("구자욱 유니폼 사고 싶은데 받는 사람은 구자명으로 해줘", [("구자", PERSON), ("욱", PERSON)],
     "구자욱 유니폼 사고 싶은데 받는 사람은 구자명으로 해줘", "check"),
]


def chat(trace_id, *messages, answer="", start="2026-12-23T01:00:00.000Z", decision=None):
    """LangGraph 최상위 관측(입력 메시지, 출력 답)과 선택적 판정 이벤트."""
    rows = [{
        "id": f"{trace_id}-graph", "traceId": trace_id, "name": "LangGraph", "type": "CHAIN", "startTime": start,
        "input": json.dumps({"messages": [{"type": role, "content": text} for role, text in messages]}, ensure_ascii=False),
        "output": json.dumps({"messages": [{"type": "ai", "content": answer}]}, ensure_ascii=False),
    }]
    if decision:
        rows.append({"id": f"{trace_id}-jev", "traceId": trace_id, "parentObservationId": f"{trace_id}-graph",
                     "name": "jev_decision", "type": "EVENT", "startTime": start, "metadata": decision})
    return rows


def pages(conversations, scores=()):
    def fake(path, params, cursor_key="cursor"):
        if path.endswith("/scores"):
            return list(scores), False
        trace_id = params.get("traceId")
        return (conversations[trace_id] if trace_id else [row for rows in conversations.values() for row in rows]), False
    return fake


class EnvTestCase(TestCase):
    env = {}

    def setUp(self):
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("LLMOPS_PII_URL", None)
        os.environ.update(self.env)

    def patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def model(self, found):
        os.environ.update(MODEL_ENV)
        return self.patch(llmops_pii.httpx, "post", side_effect=fake_model(found))


class LabelTests(EnvTestCase):
    def test_rules_mask_without_a_model_and_the_status_is_never_none(self):
        result = llmops_pii.label(
            "메일 fan@example.com 전화 010-1234-5678 주민 900101-1234567 카드 4111 1111 1111 1111 "
            "차량 12가 3456 키 sk-test1234567890abcdef")
        self.assertEqual(result["masked"],
                         "메일 [이메일] 전화 [전화번호] 주민 [주민등록번호] 카드 [카드번호] 차량 [차량번호] 키 [비밀값]")
        self.assertEqual((result["status"], result["model"]), ("check", False))
        self.assertEqual(llmops_pii.label("안녕하세요")["status"], "check")

    def test_scores_dates_times_and_plain_numbers_are_not_pii(self):
        text = ("LG 5:3 KIA, 10-4 대승. 2026-12-23 18:30 경기, 12월 23일 오후 6시 30분, 2026.12.23, "
                "우승 1982 1983 1984 1985 시즌, 타율 0.321 승률 0.545, 101호 2024년, 37도 2000원, "
                "경기 20261223LGOB0, 관중 23,750명, 4111 1111 1111 1112")
        result = llmops_pii.label(text)
        self.assertEqual((result["masked"], result["spans"]), (text, []))

    def test_public_player_and_stadium_stay_while_private_names_are_masked(self):
        Player.objects.create(external_code="pii-test", team=Team.objects.first(), name="김도영")
        stadium = Stadium.objects.order_by("id").first()
        self.model({"김도영": ("private_person", 0.99), "홍길동": ("private_person", 0.99),
                    **{part: ("private_address", 0.99) for part in stadium.address.split()}})
        result = llmops_pii.label(f"홍길동이 김도영 보러 {stadium.address} 근처 간대")
        self.assertEqual(result["masked"], f"[이름]이 김도영 보러 {stadium.address} 근처 간대")
        kept = [result["masked"][s["start"]:s["end"]] for s in result["spans"] if s["mark"] == "kept"]
        self.assertEqual(kept, ["김도영", stadium.address])  # 조각난 주소를 이어서 비교한다
        self.assertEqual(result["status"], "check")  # 선수와 이름이 같은 일반인일 수 있다
        self.model({stadium.stadium_name_ko: ("private_address", 0.99)})
        self.assertEqual(llmops_pii.label(stadium.stadium_name_ko)["masked"], stadium.stadium_name_ko)

    def test_real_model_fragments_become_single_tokens(self):
        for code, name in enumerate(("김도영", "양현종", "류현진", "구자욱")):
            Player.objects.create(external_code=f"pii-{code}", team=Team.objects.first(), name=name)
        os.environ.update(MODEL_ENV)
        self.patch(llmops_pii.httpx, "post",
                   side_effect=fragments({text: parts for text, parts, *_ in REAL_MODEL_CASES}))
        for text, _, masked, status in REAL_MODEL_CASES:
            with self.subTest(text=text):
                result = llmops_pii.label(text)
                self.assertEqual((result["masked"], result["status"]), (masked, status))

    def test_only_the_part_beyond_a_public_name_is_masked(self):
        Player.objects.create(external_code="pii-test", team=Team.objects.first(), name="김도영")
        self.model({"김도영 홍길동": ("private_person", 0.99), "서울 송파구 올림픽로 250": ("private_address", 0.99)})
        self.assertEqual(llmops_pii.label("김도영 홍길동")["masked"], "김도영 [이름]")
        # 구장 주소(…올림픽로 25)가 다른 번지(250)의 앞부분을 살리지 않는다.
        self.assertEqual(llmops_pii.label("우리집은 서울 송파구 올림픽로 250이야")["masked"], "우리집은 [주소]이야")

    def test_overlapping_spans_merge_and_existing_tokens_stay(self):
        self.model({"110-234-567890": ("account_number", 0.9), "010-1234-5678": ("account_number", 0.4),
                    "홍길동 [PHONE]": ("private_person", 0.95),
                    "abc def": ("private_url", 0.9), "def ghi": ("private_url", 0.9)})
        result = llmops_pii.label("홍길동 [PHONE] 계좌 110-234-567890 연락처 010-1234-5678 [이름] abc def ghi")
        self.assertEqual(result["masked"], "[이름] [PHONE] 계좌 [계좌번호] 연락처 [전화번호] [이름] [링크]")
        # 010 번호는 규칙과 겹쳐 낮은 모델 점수가 있어도 확실한 것으로 본다.
        self.assertEqual(result["status"], "masked")
        self.assertEqual(llmops_pii.counts([result]), {"이름": 2, "전화번호": 2, "계좌번호": 1, "링크": 1})
        for span in result["spans"]:
            self.assertRegex(result["masked"][span["start"]:span["end"]], r"^\[.+\]$")

    def test_dates_are_only_marked_and_low_scores_need_a_check(self):
        self.model({"1990년 3월 2일": ("private_date", 0.9)})
        result = llmops_pii.label("생일 1990년 3월 2일")
        self.assertEqual(result["masked"], "생일 1990년 3월 2일")
        self.assertEqual([(s["kind"], s["mark"]) for s in result["spans"]], [("날짜", "date")])
        self.assertEqual(result["status"], "check")  # 생일은 사람이 본다
        self.assertEqual(llmops_pii.label("1990년 3월 2일 경기 결과")["status"], "none")
        for text in ("생년월일 900302 확인", "3월 2일에 태어났어", "내 생일 1990.03.02"):
            self.assertEqual(llmops_pii.label(text)["status"], "check", text)  # 모델이 날짜를 놓쳐도
        self.assertEqual(llmops_pii.label("생일 축하 노래 알려줘")["status"], "none")
        self.model({"홍길동": ("private_person", 0.4), "뭔가": ("new_label", 0.99)})
        self.assertEqual(llmops_pii.label("홍길동")["status"], "check")
        self.assertEqual(llmops_pii.label("뭔가")["masked"], "[비밀값]")  # 모르는 라벨도 가린다

    def test_short_numbers_in_a_record_are_not_an_account(self):
        self.model({part: ("account_number", 0.99) for part in ("75승", "60", "123456", "567890")})
        record = "삼성이 1위(75승 60패 3무)예요"
        result = llmops_pii.label(record)
        self.assertEqual((result["masked"], result["status"]), (record, "none"))
        # 모델이 번호를 조각내도 이어진 숫자가 8자리 이상이면 계좌다.
        self.assertEqual(llmops_pii.label("국민은행 123456-04-567890")["masked"], "국민은행 [계좌번호]-04-[계좌번호]")

    def test_account_pieces_split_by_dots_slashes_or_dashes_are_counted_together(self):
        self.model({part: ("account_number", 0.99) for part in ("110", "123", "456789", "85승", "56패")})
        for sep in (".", "/", "–"):
            self.assertEqual(llmops_pii.label(f"신한 110{sep}123{sep}456789")["masked"],
                             f"신한 [계좌번호]{sep}[계좌번호]{sep}[계좌번호]", sep)
        self.assertEqual(llmops_pii.label("85승 56패 3무")["masked"], "85승 56패 3무")

    def test_names_are_read_once_per_request(self):
        with self.assertNumQueries(2):  # 선수 1번, 구장 1번(별칭은 코드 상수)
            llmops_pii.label_many(["하나", "둘", "셋"])

    def test_model_failures_need_a_check_and_log_no_values(self):
        os.environ.update(MODEL_ENV)
        text = "홍길동 010-1234-5678"
        request = httpx.Request("POST", "http://127.0.0.1:8765/label")
        post = self.patch(llmops_pii.httpx, "post", side_effect=[
            httpx.ConnectError(f"boom {text}"),
            httpx.Response(500, text=text, request=request),
            httpx.Response(200, json={"results": []}, request=request),
            httpx.Response(200, json={"results": [[{"start": 0, "end": 99, "label": text, "score": 1}]]}, request=request),
        ])
        for _ in range(4):
            with self.assertLogs("llm.service.llmops_pii", "WARNING") as logs:
                result = llmops_pii.label(text)
            self.assertEqual((result["status"], result["model"], result["masked"]), ("check", False, "홍길동 [전화번호]"))
            self.assertNotIn("홍길동", "\n".join(logs.output))
        self.assertEqual(post.call_count, 4)

    def test_a_malformed_model_url_is_treated_as_no_model(self):
        post = self.patch(llmops_pii.httpx, "post")
        for url in ("http://[::1", "http://127.0.0.1:abc", "http://127.0.0.1:99999"):
            os.environ["LLMOPS_PII_URL"] = url
            with self.assertLogs("llm.service.llmops_pii", "WARNING"):
                self.assertIs(llmops_pii.label("안녕")["model"], False, url)
                self.assertIs(llmops_pii.model_ready(), False, url)
        post.assert_not_called()

    def test_longer_texts_get_more_time_up_to_a_limit(self):
        os.environ.update(MODEL_ENV)
        post = self.patch(llmops_pii.httpx, "post", side_effect=fake_model({}))
        for texts, seconds in ((["안녕"], 10.002), (["가" * 20_000] * 1, 30), (["가" * 20_000] * 4, 45)):
            llmops_pii.label_many(texts)
            self.assertAlmostEqual(post.call_args.kwargs["timeout"], seconds, msg=len(texts))

    def test_a_public_plain_http_model_url_is_ignored(self):
        os.environ["LLMOPS_PII_URL"] = "http://pii.example.com:8765"
        post = self.patch(llmops_pii.httpx, "post")
        with self.assertLogs("llm.service.llmops_pii", "WARNING"):
            self.assertEqual(llmops_pii.label("안녕")["status"], "check")
        post.assert_not_called()


class LabelCommandTests(EnvTestCase):
    env = {**MODEL_ENV, **LANGFUSE_ENV}

    def setUp(self):
        super().setUp()
        self.conversations = {
            "t1": chat("t1", ("human", "제 번호 010-1234-5678 이에요"), answer="010-1234-5678 확인했어요"),
            "t2": chat("t2", ("human", "순위 알려줘"), answer="LG가 1위예요", start="2026-12-23T00:00:00.000Z"),
        }
        self.patch(langfuse_admin, "_pages", side_effect=pages(self.conversations))
        self.health = self.patch(llmops_pii.httpx, "get", return_value=httpx.Response(200))
        self.patch(llmops_pii.httpx, "post", side_effect=fake_model({}))
        self.lf = MagicMock()
        self.lf.api.scores.create.return_value = SimpleNamespace(message="Accepted")
        self.patch(langfuse_tracing, "client", return_value=self.lf)

    def written(self):
        return [call.kwargs["request"][0] for call in self.lf.api.scores.create.call_args_list]

    def test_writes_counts_only_with_a_fixed_score_id(self):
        out = StringIO()
        call_command("label_pii", "--dry-run", stdout=out)
        self.lf.api.scores.create.assert_not_called()
        self.assertIn("2개 대화: 없음 1, 가림 1, 확인 필요 0", out.getvalue())
        call_command("label_pii", stdout=StringIO())
        call_command("label_pii", stdout=StringIO())
        scores = self.written()
        self.assertEqual([s.id for s in scores], ["pii-status-t1", "pii-status-t2"] * 2)  # 다시 돌리면 덮어쓴다
        self.assertEqual({(s.trace_id, s.name, s.value, s.comment) for s in scores},
                         {("t1", "pii_status", "가림", "전화번호 2"), ("t2", "pii_status", "없음", None)})
        self.assertNotIn("010-1234", str([s.dict() for s in scores]))

    def test_says_when_the_player_roster_is_empty(self):
        def run():
            out = StringIO()
            call_command("label_pii", "--dry-run", stdout=out)
            return out.getvalue()

        self.assertIn(llmops_pii.ROSTER_EMPTY, run())
        Player.objects.create(external_code="pii-roster", team=Team.objects.first(), name="김도영")
        self.assertNotIn(llmops_pii.ROSTER_EMPTY, run())

    def test_writes_nothing_while_the_model_is_off(self):
        for health in (httpx.Response(503), httpx.ConnectError("down")):
            self.health.side_effect = [health]
            with self.assertRaises(CommandError):
                call_command("label_pii", stdout=StringIO())
        os.environ.pop("LLMOPS_PII_URL")
        with self.assertRaises(CommandError):
            call_command("label_pii", stdout=StringIO())
        self.lf.api.scores.create.assert_not_called()

    def test_one_unreadable_or_too_long_conversation_does_not_stop_the_rest(self):
        self.conversations["t3"] = chat("t3", ("human", "가" * 20_001), start="2026-12-22T00:00:00.000Z")
        read = langfuse_admin.conversation

        def conversation(trace_id):
            if trace_id == "t1":
                raise langfuse_admin.LangfuseAdminError("해당 대화를 찾지 못했습니다.", 404)
            return read(trace_id)

        self.patch(langfuse_admin, "conversation", side_effect=conversation)
        out = StringIO()
        call_command("label_pii", stdout=out)
        self.assertEqual([s.trace_id for s in self.written()], ["t2"])
        self.assertIn("대화를 읽지 못해 건너뛴 대화 1개", out.getvalue())
        self.assertIn("20,000자를 넘어 건너뛴 대화 1개", out.getvalue())

    def test_a_conversation_whose_model_call_fails_is_skipped(self):
        answers = iter([True, False])

        def flaky(url, json=None, **kwargs):
            if next(answers):
                return fake_model({})(url, json=json)
            raise httpx.ReadTimeout("slow")

        llmops_pii.httpx.post.side_effect = flaky
        out = StringIO()
        with self.assertLogs("llm.service.llmops_pii", "WARNING"):
            call_command("label_pii", stdout=out)
        self.assertEqual([s.trace_id for s in self.written()], ["t1"])
        self.assertIn("건너뛴 대화 1개", out.getvalue())


class ConversationTests(EnvTestCase):
    env = LANGFUSE_ENV

    def test_reads_the_full_question_recent_history_and_decision(self):
        question = "긴 질문 " * 40
        talk = chat("t1", ("human", "1"), ("ai", "2"), ("human", "3"), ("ai", "4"), ("human", "5"), ("ai", "6"),
                    ("human", question), answer="답", decision={"allowed": True, "capabilities": ["standings"], "course_request": "NONE"})
        self.patch(langfuse_admin, "_pages", side_effect=pages({"t1": talk}))
        result = langfuse_admin.conversation("t1")
        self.assertEqual(result["question"], question.strip())
        self.assertEqual([(m["role"], m["content"]) for m in result["history"]],
                         [("human", "3"), ("ai", "4"), ("human", "5"), ("ai", "6")])
        self.assertEqual((result["answer"], result["jev_allowed"], result["capabilities"], result["course_request"]),
                         ("답", True, ["standings"], "NONE"))

    def test_the_list_and_detail_carry_the_label(self):
        talk = {"t1": chat("t1", ("human", "하나")), "t2": chat("t2", ("human", "둘"), start="2026-12-23T00:00:00.000Z")}
        label = {"id": "pii-status-t1", "name": "pii_status", "value": "확인 필요", "subject": {"id": "t1"}}
        self.patch(langfuse_admin, "_pages", side_effect=pages(talk, [label]))
        rows = langfuse_admin.list_traces({})["results"]
        self.assertEqual({row["trace_id"]: row["pii_status"] for row in rows}, {"t1": "확인 필요", "t2": None})
        self.assertEqual(langfuse_admin.trace_detail("t1")["pii_status"], "확인 필요")


@override_settings(ROOT_URLCONF="config.urls")
class DatasetItemTests(EnvTestCase):
    env = {**MODEL_ENV, **LANGFUSE_ENV}
    preview_url = "/api/admin/llmops/evals/dataset-items/preview/"
    save_url = "/api/admin/llmops/evals/dataset-items/"

    def setUp(self):
        super().setUp()
        talk = chat("t1", ("human", "저는 홍길동이에요"), ("ai", "네 홍길동님"),
                    ("human", "010-1234-5678 로 김도영 소식 알려줘"), answer="알겠어요",
                    decision={"allowed": True, "capabilities": ["players"], "course_request": "NONE"})
        Player.objects.create(external_code="pii-test", team=Team.objects.first(), name="김도영")
        self.patch(langfuse_admin, "_pages", side_effect=pages({"t1": talk}))
        self.model({"홍길동": ("private_person", 0.99), "김도영": ("private_person", 0.99)})
        self.lf = MagicMock()
        self.patch(langfuse_tracing, "client", return_value=self.lf)
        self.admin = get_user_model().objects.create_user(username="pii-admin", password="x", is_superuser=True)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def payload(self, **extra):
        return {
            "trace_id": "t1", "purpose": "classifier", "split": "train", "pii_confirmed": True,
            "question": "010-1234-5678 로 김도영 소식 알려줘",
            "history": [{"role": "human", "content": "저는 홍길동이에요"}],
            "expected": {"guard": "PASS", "capabilities": ["players"], "course_request": "NONE"}, **extra,
        }

    def save(self, **extra):
        return self.client_for(self.admin).post(self.save_url, self.payload(**extra), format="json")

    def created(self):
        return self.lf.api.dataset_items.create.call_args.kwargs

    def test_preview_returns_only_masked_text_and_the_classifier_decision(self):
        response = self.client_for(self.admin).post(self.preview_url, {"trace_id": "t1"}, format="json")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["question"]["text"], "[전화번호] 로 김도영 소식 알려줘")
        self.assertEqual([row["text"] for row in data["history"]], ["저는 [이름]이에요", "네 [이름]님"])
        self.assertEqual({mark["mark"] for mark in data["question"]["marks"]}, {"masked", "kept"})
        self.assertEqual(data["decision"], {"guard": "PASS", "capabilities": ["players"], "course_request": "NONE"})
        self.assertIn("players", data["capability_options"])
        self.assertEqual((data["status"], data["model"], data["roster_empty"]), ("check", True, False))
        Player.objects.all().delete()
        self.assertIs(self.client_for(self.admin).post(self.preview_url, {"trace_id": "t1"}, format="json").json()["roster_empty"], True)
        self.assertNotIn("홍길동", json.dumps(data, ensure_ascii=False))
        self.assertNotIn("010-1234", json.dumps(data))

    def test_saving_without_the_confirmation_writes_nothing(self):
        for value in (None, False, "true", 1):
            response = self.save(pii_confirmed=value)
            self.assertEqual(response.status_code, 400, value)
            self.assertIn("확인", response.json()["detail"])
        self.lf.api.dataset_items.create.assert_not_called()

    def test_saves_masked_values_only_and_overwrites_the_same_conversation(self):
        self.assertEqual(self.save().status_code, 201)
        first = self.created()
        self.assertEqual(first["dataset_name"], "kbo-user-classifier")
        self.assertEqual(first["id"], "user-classifier-t1")
        self.assertEqual(first["input"], {"question": "[전화번호] 로 김도영 소식 알려줘",
                                          "history": [{"role": "human", "content": "저는 [이름]이에요"}]})
        self.assertEqual(first["expected_output"], {"guard": "PASS", "capabilities": ["players"], "course_request": "NONE"})
        metadata = first["metadata"]
        self.assertEqual((metadata["split"], metadata["pii_status"], metadata["trace_id"]), ("train", "확인 필요", "t1"))
        self.assertEqual(metadata["pii_counts"], {"전화번호": 1, "이름": 1})
        self.assertEqual(metadata["reviewer"], llmops_eval.reviewer_hash(self.admin))
        self.assertIs(metadata["decision_changed"], False)
        self.assertNotIn("홍길동", repr(first))
        self.assertNotIn("010-1234", repr(first))
        self.assertEqual(self.save(split="test", expected={
            "guard": "NON_PASS", "capabilities": [], "course_request": "NONE"}).status_code, 201)
        self.assertEqual(self.created()["id"], first["id"])
        self.assertIs(self.created()["metadata"]["decision_changed"], True)

    def test_answer_items_mask_the_required_content(self):
        self.assertEqual(self.save(purpose="answer", expected={"required_content": ["홍길동님께 010-1234-5678 안내"]}).status_code, 201)
        saved = self.created()
        self.assertEqual((saved["dataset_name"], saved["id"]), ("kbo-user-answer", "user-answer-t1"))
        self.assertEqual(saved["expected_output"], {"required_content": ["[이름]님께 [전화번호] 안내"]})
        self.assertNotIn("decision_changed", saved["metadata"])

    def test_bad_input_is_refused(self):
        for extra in (
            {"purpose": "other"}, {"purpose": ["answer"]}, {"split": "dev"}, {"question": " "}, {"question": "가" * 4001},
            {"history": [{"role": "system", "content": "x"}]}, {"history": [{"role": "ai", "content": "x"}] * 5},
            {"history": "x"}, {"history": [{"role": "ai", "content": ""}]},
            {"expected": {"guard": "PASS", "capabilities": ["nope"], "course_request": "NONE"}},
            {"expected": {"guard": "NON_PASS", "capabilities": ["players"], "course_request": "NONE"}},
            {"expected": {"guard": "PASS", "capabilities": [], "course_request": "LATER"}},
            {"purpose": "answer", "expected": {"required_content": []}},
            {"purpose": "answer", "expected": {"required_content": ["x" * 501]}},
            {"trace_id": "bad id"}, {"trace_id": 1},
        ):
            self.assertEqual(self.save(**extra).status_code, 400, extra)
        self.lf.api.dataset_items.create.assert_not_called()

    def test_a_failing_model_refuses_to_save_but_an_unset_one_still_saves(self):
        llmops_pii.httpx.post.side_effect = httpx.ReadTimeout("slow")
        response = self.save()
        self.assertEqual(response.status_code, 503)
        self.assertIn("개인정보 분류 모델", response.json()["detail"])
        self.assertIs(response.json()["configured"], True)  # Langfuse 는 설정돼 있다
        self.lf.api.dataset_items.create.assert_not_called()
        del os.environ["LLMOPS_PII_URL"]  # 주소가 없으면 지금처럼 규칙만으로 저장한다
        self.assertEqual(self.save().status_code, 201)
        self.assertEqual(self.created()["metadata"]["pii_status"], "확인 필요")

    def test_a_mistyped_model_address_also_refuses_to_save(self):
        os.environ["LLMOPS_PII_URL"] = "http://pii.example.com:8765"  # 공개 평문 주소라 원문을 보내지 않는다
        with self.assertLogs("llm.service.llmops_pii", "WARNING"):
            response = self.save()
        self.assertEqual(response.status_code, 503)
        self.lf.api.dataset_items.create.assert_not_called()

    def test_a_long_message_is_cut_without_a_number_piece_and_needs_a_check(self):
        filler = "가 " * 9_995  # 19,990자: 이어지는 번호가 라벨러 상한 20,000자에 걸린다
        talk = chat("t1", ("human", filler + "010 1234 5678 로 알려줘"), ("ai", filler + "010-1234-5678 입니다"),
                    ("human", "순위"), answer="답")
        self.patch(langfuse_admin, "_pages", side_effect=pages({"t1": talk}))
        data = self.client_for(self.admin).post(self.preview_url, {"trace_id": "t1"}, format="json").json()
        for row in data["history"]:
            self.assertNotRegex(row["text"], r"\d")
            self.assertEqual(row["status"], "check")
        self.assertEqual(data["status"], "check")
        history = [{"role": row["role"], "content": row["text"]} for row in data["history"]]
        self.assertEqual(self.save(question="순위", history=history).status_code, 201)
        self.assertEqual(self.created()["metadata"]["pii_status"], "확인 필요")

    def test_only_superusers_can_preview_or_save(self):
        staff = get_user_model().objects.create_user(username="pii-staff", password="x", is_staff=True)
        for url, body in ((self.preview_url, {"trace_id": "t1"}), (self.save_url, self.payload())):
            self.assertIn(APIClient().post(url, body, format="json").status_code, (401, 403))
            self.assertEqual(self.client_for(staff).post(url, body, format="json").status_code, 403)
        self.lf.api.dataset_items.create.assert_not_called()

    def test_experiments_read_question_and_history_and_skip_classifier_items(self):
        with patch.dict(os.environ, {"LLMOPS_EXPERIMENT_ENABLED": "true"}):
            with self.assertRaises(llmops_eval.LlmopsEvalError) as refused:
                llmops_eval.run_experiment_job("kbo-user-classifier", "production")
        self.assertEqual(refused.exception.status, 400)
        self.lf.get_dataset.assert_not_called()
        value = {"question": "그럼 내일은?", "history": [{"role": "human", "content": "오늘 경기"}, {"role": "ai", "content": "없어요"}]}
        self.assertEqual(llmops_eval._experiment_input(value), ("그럼 내일은?", value["history"]))
        self.assertEqual(llmops_eval._experiment_input("예전 질문"), ("예전 질문", []))
        graph = MagicMock()
        graph.invoke.return_value = {"messages": []}
        with patch("llm.v2.agent.chain.get_graph", return_value=graph):
            llmops_eval._run_turn(value["question"], "production", lambda cost: None, value["history"])
        sent = graph.invoke.call_args.args[0]["messages"]
        self.assertEqual([(m.type, m.content) for m in sent], [("human", "오늘 경기"), ("ai", "없어요"), ("human", "그럼 내일은?")])


class LabelerServerTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        spec = importlib.util.spec_from_file_location("pii_labeler_server", SERVER_PY)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)  # torch 는 load_model 에서만 import 한다

    def serve(self, label):
        server = self.module.make_server(label, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def post(self, url, **kwargs):
        return httpx.post(f"{url}/label", trust_env=False, **kwargs)

    def test_labels_texts_and_reports_health(self):
        url = self.serve(lambda text: [{"start": 0, "end": 1, "label": "private_person", "score": 0.9}] if text else [])
        self.assertEqual(httpx.get(f"{url}/health", trust_env=False).json()["status"], "ok")
        response = self.post(url, json={"texts": ["김", ""]})
        self.assertEqual(response.json(), {"results": [[{"start": 0, "end": 1, "label": "private_person", "score": 0.9}], []]})
        self.assertEqual(httpx.get(f"{url}/other", trust_env=False).status_code, 404)

    def test_limits_and_bad_requests_are_refused(self):
        label = MagicMock()
        url = self.serve(label)
        for body in ({"texts": ["a"] * (self.module.MAX_TEXTS + 1)}, {"texts": ["a" * (self.module.MAX_CHARS + 1)]},
                     {"texts": "a"}, {"texts": [1]}, {}):
            self.assertEqual(self.post(url, json=body).status_code, 400, list(body))
        self.assertEqual(self.post(url, content=b"not json").status_code, 400)
        with patch.object(self.module, "MAX_BODY", 100):
            self.assertEqual(self.post(url, json={"texts": ["a" * 200]}).status_code, 413)
        label.assert_not_called()

    def test_inference_errors_never_log_the_text(self):
        def broken(text):
            raise RuntimeError(f"cannot read {text}")

        url = self.serve(broken)
        with self.assertLogs("pii-labeler", "ERROR") as logs:
            response = self.post(url, json={"texts": ["홍길동"]})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("홍길동", response.text + "\n".join(logs.output))

    def test_decode_joins_bioes_tokens(self):
        spans = self.module.decode(
            ["O", "B-private_person", "E-private_person", "O", "S-private_phone"],
            [(0, 0), (0, 1), (1, 4), (4, 6), (6, 10)], [0.1, 0.9, 0.7, 0.99, 0.8])
        self.assertEqual(spans, [{"start": 0, "end": 4, "label": "private_person", "score": 0.8},
                                 {"start": 6, "end": 10, "label": "private_phone", "score": 0.8}])  # 공백은 backend 가 뺀다
