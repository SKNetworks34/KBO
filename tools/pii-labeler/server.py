#!/usr/bin/env python3
"""개인정보 라벨러: 공개 토큰 분류 모델을 로컬 HTTP 로만 연다. 원문과 찾은 값은 로그에 남기지 않는다.

POST /label {"texts": [...]} -> {"results": [[{"start", "end", "label", "score"}, ...], ...]}
GET /health
"""
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = os.environ.get("PII_MODEL", "Prakani-Harness/privacy-filter-korean")  # Apache-2.0
REVISION = os.environ.get("PII_REVISION", "e3706081aa61d8e49db75cd3f733bfa1ea074eb3")
MAX_BODY = 2_000_000  # bytes
MAX_TEXTS = 32
MAX_CHARS = 20_000  # 글 하나
log = logging.getLogger("pii-labeler")


def decode(text, tags, offsets, scores):
    """토큰별 BIOES/BIO 태그를 문자 구간으로 묶는다. 앞뒤 공백은 빼고 score 는 토큰 확률 평균이다."""
    spans, current = [], None  # [start, end, label, [scores]]
    for tag, (start, end), score in zip(tags, offsets, scores):
        if start == end:  # 특수 토큰
            continue
        if tag == "O":
            current = None
            continue
        prefix, _, name = tag.partition("-")
        if current and current[2] == name and prefix in ("I", "E"):
            current[1] = max(current[1], end)
            current[3].append(score)
        else:
            current = [start, end, name, [score]]
            spans.append(current)
        if prefix in ("E", "S"):
            current = None
    out = []
    for start, end, name, values in spans:
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start < end:
            out.append({"start": start, "end": end, "label": name, "score": round(sum(values) / len(values), 4)})
    return out


def load_model():
    """모델을 한 번 올리고 text -> spans 함수를 돌려준다. torch 는 여기서만 import 한다."""
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=REVISION)
    model = AutoModelForTokenClassification.from_pretrained(MODEL, revision=REVISION, use_safetensors=True)
    model.eval()

    def label(text):
        if not text.strip():
            return []
        # ponytail: 글 전체를 한 번에 추론한다. 긴 답이 느리면 창(window) 단위로 나눈다.
        encoded = tokenizer(text, return_offsets_mapping=True, return_tensors="pt")
        offsets = encoded.pop("offset_mapping")[0].tolist()
        with torch.inference_mode():
            scores, ids = model(**encoded).logits[0].float().softmax(-1).max(-1)
        return decode(text, [model.config.id2label[i] for i in ids.tolist()], offsets, scores.tolist())

    return label


def make_server(label, host="127.0.0.1", port=8765):
    lock = threading.Lock()  # CPU 추론은 한 번에 하나. /health 는 기다리지 않는다.

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):  # 접근 로그도 남기지 않는다
            pass

        def reply(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != "/health":
                return self.reply(404, {"error": "not found"})
            self.reply(200, {"status": "ok", "model": MODEL, "revision": REVISION})

        def do_POST(self):
            if self.path != "/label":
                return self.reply(404, {"error": "not found"})
            try:
                size = max(int(self.headers.get("Content-Length") or 0), 0)
            except ValueError:
                size = 0
            if size > MAX_BODY:
                while size > 0 and (chunk := self.rfile.read(min(size, 65536))):  # 다 읽고 답해야 413 이 전달된다
                    size -= len(chunk)
                return self.reply(413, {"error": "request too large"})
            try:
                texts = json.loads(self.rfile.read(size))["texts"]
            except (ValueError, KeyError, TypeError):
                return self.reply(400, {"error": "texts is required"})
            if not (isinstance(texts, list) and len(texts) <= MAX_TEXTS
                    and all(isinstance(text, str) and len(text) <= MAX_CHARS for text in texts)):
                return self.reply(400, {"error": f"texts: up to {MAX_TEXTS} strings of {MAX_CHARS} characters"})
            try:
                with lock:
                    results = [label(text) for text in texts]
            except Exception as exc:  # 예외 메시지에는 원문이 섞일 수 있어 종류만 남긴다
                log.error("inference failed: %s", type(exc).__name__)
                return self.reply(500, {"error": "inference failed"})
            self.reply(200, {"results": results})

    return ThreadingHTTPServer((host, port), Handler)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    host, port = os.environ.get("PII_HOST", "127.0.0.1"), int(os.environ.get("PII_PORT", "8765"))
    server = make_server(load_model(), host, port)
    log.info("listening on %s:%s model=%s revision=%s", host, port, MODEL, REVISION)
    server.serve_forever()


if __name__ == "__main__":
    main()
