"""실사용 시험용 Gemini 통신 바꿔 끼우기 (11/27). 환경 변수가 있을 때만 쓰임 (평소 넷닥에는 영향 없음).

  NETDOC_AI_TAPE=폴더      Gemini 요청과 답을 그 폴더의 tape.jsonl에 기록. 같은 요청이 다시 오면 기록된 답을 그대로 돌려줌
                            (첫 실행은 진짜 Gemini, 다시 돌릴 때는 같은 답이라 고친 뒤 확인이 같은 조건이 되고 사용량도 안 듦)
  NETDOC_AI_FAULTS=timeout:0.05,busy:0.05,down:0.03,badjson:0.03
                            글 생성 요청마다 그 비율로 실패를 일부러 냄. 넷닥의 진짜 Gemini 처리 코드는 그대로 두고 통신만 바꿈
                            timeout = 시간 초과, busy = HTTP 503 붐빔, down = 연결 끊김, badjson = 답이 깨진 JSON
일으킨 실패는 같은 폴더의 faults.jsonl에 남김 (시험 보고서용). 키는 기록하지 않음 (키는 헤더로만 가고 요청 본문에 없음).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import random
import threading
import time
import urllib.error
from pathlib import Path

BAD = b'{"candidates":[{"content":{"parts":[{"text":"{\\"action\\": \\"plan\\", \\"reply\\": "}]}}]}'


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _faults(spec: str) -> dict[str, float]:
    out = {}
    for part in (spec or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            try:
                out[k.strip()] = float(v)
            except ValueError:
                pass
    return out


class TapeOpener:
    def __init__(self, inner, folder: str | None, faults: str = "", seed: int | None = None):
        self.inner = inner
        self.dir = Path(folder) if folder else None
        self.faults = _faults(faults)
        self.rng = random.Random(seed)
        self.lock = threading.Lock()
        self.tape: dict[str, str] = {}
        if self.dir:
            self.dir.mkdir(parents=True, exist_ok=True)
            p = self.dir / "tape.jsonl"
            if p.exists():
                for line in p.read_text(encoding="utf-8").splitlines():
                    try:
                        d = json.loads(line)
                        self.tape[d["key"]] = d["body"]
                    except (ValueError, KeyError):
                        pass

    def _log(self, name: str, d: dict) -> None:
        if self.dir:
            with self.lock, (self.dir / name).open("a", encoding="utf-8") as f:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")

    def open(self, req, timeout=None):
        url = req.full_url
        gen = ":generateContent" in url
        if gen and self.faults:
            for kind, p in self.faults.items():
                if self.rng.random() < p:
                    self._log("faults.jsonl", {"t": time.strftime("%H:%M:%S"), "kind": kind})
                    if kind == "timeout":
                        raise TimeoutError("가상 시간 초과 (시험)")
                    if kind == "down":
                        raise urllib.error.URLError("가상 연결 끊김 (시험)")
                    if kind == "busy":
                        raise urllib.error.HTTPError(url, 503, "overloaded", {}, io.BytesIO(
                            b'{"error":{"code":503,"message":"The model is overloaded (test)","status":"UNAVAILABLE"}}'))
                    if kind == "badjson":
                        return _Resp(BAD)
        key = hashlib.sha1((req.get_method() + url).encode() + (req.data or b"")).hexdigest()
        with self.lock:
            hit = self.tape.get(key)
        if hit is not None:
            return _Resp(hit.encode("utf-8"))
        with self.inner.open(req, timeout=timeout) as r:
            body = r.read()
        if self.dir and gen:
            with self.lock:
                self.tape[key] = body.decode("utf-8", "replace")
            self._log("tape.jsonl", {"key": key, "body": body.decode("utf-8", "replace")})
        return _Resp(body)


def maybe_wrap(opener):
    """환경 변수가 없으면 그대로 돌려줌"""
    folder, faults = os.environ.get("NETDOC_AI_TAPE"), os.environ.get("NETDOC_AI_FAULTS", "")
    if not folder and not faults:
        return opener
    seed = os.environ.get("NETDOC_AI_SEED")
    return TapeOpener(opener, folder, faults, int(seed) if seed else None)
