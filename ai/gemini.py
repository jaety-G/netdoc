"""외부 AI (Google Gemini API) + 인터넷이 안 될 때만 로컬 AI(Ollama netdoc).

HybridClient는 OllamaClient와 같은 모양(chat, chat_custom, available, warmup, sync_model, model)이라
진단·추가 검사·안내 쓰기·증상 읽기 코드는 바꾸지 않는다.

  1. Gemini 키가 있고 외부 AI가 켜져 있으면 Gemini에 먼저 묻는다 (보통 몇 초, 로컬은 40~150초)
  2. 연결 실패(와이파이 끊김)·한도 초과(429)·서버 오류면 바로 로컬 AI로 (잠시 Gemini를 쉬게 함)
  3. 키가 틀렸으면(401·403) 설정을 바꿀 때까지 Gemini를 쓰지 않음
보내는 것: 검사 요약 글(공유기 주소·IP·DNS 서버 이름 포함)과 넷닥 지시문. 화면에 'Gemini'로 표시한다.
키는 DATA/ai_settings.json 또는 환경 변수 GEMINI_API_KEY. exe 안에는 넣지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

import netdoc_paths

API = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_SEC = 40
CHAT_TIMEOUT_SEC = 12           # 채팅 비서: 연결은 됐지만 나쁠 때 오래 기다리지 않고 로컬 AI로 (11/25)
CONNECT_FAIL_REST_SEC = 20      # 연결 실패: 20초 동안 로컬만 (끊긴 동안 매번 기다리지 않게, 다시 붙으면 곧 Gemini로)
QUOTA_REST_SEC = 600            # 한도 초과: 10분 쉬기
BUSY_REST_SEC = 60              # 모델 하나가 붐빔(503): 1분 동안 그 모델은 건너뛰고 다음 모델
SETTINGS = "ai_settings.json"
# 무료로 쓰기 좋은 가벼운 모델부터 (실제 이름은 키로 목록을 받아 고른다)
PREFER = (r"flash-lite", r"flash")
SKIP = re.compile(r"preview|exp|image|tts|live|audio|thinking|embedding|aqa|learnlm|gemma", re.I)


class ExternalDown(Exception):
    """Gemini를 지금 쓸 수 없음 (연결 실패·한도·서버 오류·키 오류) → 로컬 AI로"""
    def __init__(self, msg: str, kind: str = "net"):
        super().__init__(msg)
        self.kind = kind          # net / quota / auth / server / bad


# ---------------------------------------------------------------- 설정
def _path():
    return netdoc_paths.DATA / SETTINGS


def load_settings() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    key = os.environ.get("GEMINI_API_KEY") or d.get("gemini_key") or ""
    return {"gemini_key": key.strip(), "gemini_model": (d.get("gemini_model") or "").strip(),
            "external": d.get("external", True) is not False,
            "key_from_env": bool(os.environ.get("GEMINI_API_KEY"))}


def save_settings(**kw) -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    for k in ("gemini_key", "gemini_model", "external"):
        if k in kw and kw[k] is not None:
            d[k] = kw[k].strip() if isinstance(kw[k], str) else kw[k]
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return load_settings()


def mask(key: str) -> str:
    return f"{key[:4]}…{key[-4:]}" if len(key) > 10 else ("설정됨" if key else "")


# ---------------------------------------------------------------- Gemini
def to_gemini_schema(s):
    """JSON 스키마 → Gemini responseSchema (지원하는 칸만, 형식 이름은 대문자)"""
    if not isinstance(s, dict):
        return s
    out = {}
    t = s.get("type")
    if isinstance(t, str):
        out["type"] = t.upper()
    for k in ("description", "enum", "required", "nullable", "minItems", "maxItems", "format"):
        if k in s:
            out[k] = s[k]
    if "properties" in s:
        out["properties"] = {k: to_gemini_schema(v) for k, v in s["properties"].items()}
    if "items" in s:
        out["items"] = to_gemini_schema(s["items"])
    return out


class GeminiClient:
    def __init__(self, key: str, model: str = "", timeout: int = TIMEOUT_SEC, opener=None):
        self.key = key
        self.want = model
        self.timeout = timeout
        self._model = model or ""
        # 시스템 프록시는 쓰되(학교·회사망), 실패하면 로컬로 넘어가므로 따로 고치지 않는다
        if opener is None:          # 실사용 시험 때만 통신을 기록·재생하거나 실패를 일부러 냄 (ai/tape.py, 환경 변수가 있을 때만)
            from ai.tape import maybe_wrap
            opener = maybe_wrap(urllib.request.build_opener())
        self._opener = opener
        self._bad_models: dict[str, float] = {}

    @property
    def model(self) -> str:
        return self._model or self.want or "gemini"

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{API}/{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json", "x-goog-api-key": self.key})
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:400]
            kind = ("auth" if e.code in (401, 403) else "quota" if e.code == 429 else "notfound" if e.code == 404
                    else "bad" if e.code == 400 else "busy" if e.code == 503 else "server")
            raise ExternalDown(f"Gemini HTTP {e.code}: {detail}", kind)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            raise ExternalDown(f"Gemini에 연결할 수 없음: {e}", "net")

    def models(self) -> list[str]:
        """이 키로 쓸 수 있는 글 생성 모델 이름 (가벼운 모델·새 버전 순)"""
        d = self._call("GET", "models?pageSize=200", timeout=10)
        names = [m["name"].split("/", 1)[-1] for m in d.get("models") or []
                 if "generateContent" in (m.get("supportedGenerationMethods") or []) and not SKIP.search(m.get("name", ""))]

        def ver(n):
            v = re.search(r"(\d+(?:\.\d+)?)", n)
            return float(v.group(1)) if v else 0.0
        out = []
        for pat in PREFER:
            for n in sorted([n for n in names if re.search(pat, n) and n not in out], key=ver, reverse=True):
                out.append(n)
        return out

    def _candidates(self) -> list[str]:
        now = time.monotonic()
        if self.want:
            base = [self.want]
        else:
            if not getattr(self, "_listed", None):
                self._listed = self.models()
            base = self._listed
        return [m for m in base if self._bad_models.get(m, 0) < now] or base[:1]

    def generate(self, system: str, content: str, schema: dict | None, cancel=None, timeout: float | None = None) -> dict:
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": content}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048,
                                     "responseMimeType": "application/json"}}
        if schema:
            body["generationConfig"]["responseSchema"] = to_gemini_schema(schema)
        last: ExternalDown | None = None
        for m in self._candidates()[:3]:
            t0 = time.perf_counter()
            try:
                try:
                    d = self._call("POST", f"models/{m}:generateContent", body, timeout)
                except ExternalDown as e:
                    if e.kind != "bad" or "responseSchema" not in body["generationConfig"]:
                        raise
                    # 스키마 형식을 받지 않는 모델: JSON으로만 요청하고 내용은 넷닥이 검증
                    b2 = json.loads(json.dumps(body))
                    b2["generationConfig"].pop("responseSchema", None)
                    d = self._call("POST", f"models/{m}:generateContent", b2, timeout)
            except ExternalDown as e:
                last = e
                if e.kind in ("quota", "notfound", "busy"):      # 이 모델만 막힘·붐빔 → 다음 모델
                    # 붐빔(503)은 잠깐만 피함 (11/25 채팅 40개 점검: flash-lite가 '수요가 많음'으로 18번 실패)
                    self._bad_models[m] = time.monotonic() + (BUSY_REST_SEC if e.kind == "busy" else QUOTA_REST_SEC)
                    continue
                raise
            if cancel is not None and cancel.is_set():
                from ai.netdoc import Cancelled
                raise Cancelled()
            cands = d.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            if not text:
                raise ExternalDown(f"Gemini 답이 비어 있음: {str(d)[:200]}", "server")
            self._model = m
            u = d.get("usageMetadata") or {}
            sec = time.perf_counter() - t0
            return {"message": {"role": "assistant", "content": text}, "model": m, "source": "gemini",
                    "total_duration": int(sec * 1e9), "prompt_eval_count": u.get("promptTokenCount") or 0,
                    "eval_count": u.get("candidatesTokenCount") or 0, "eval_duration": int(sec * 1e9)}
        raise last or ExternalDown("쓸 수 있는 Gemini 모델이 없음", "quota")


# ---------------------------------------------------------------- 외부 먼저, 안 되면 로컬
class HybridClient:
    def __init__(self, local, settings: dict | None = None, gemini_factory=GeminiClient):
        self.local = local
        self._factory = gemini_factory
        self._lock = threading.Lock()
        self.rest_until = 0.0
        self.disabled_reason = ""
        self.last_source = ""
        self.last_error = ""
        self.on_call = None             # 호출 기록 받는 곳 (server/main.py가 저장소 save_ai_call을 연결)
        self.configure(settings or load_settings())

    # 설정 바꾸기 (화면에서 키를 넣거나 외부 AI를 끄면)
    def configure(self, s: dict) -> None:
        with self._lock:
            self.settings = s
            self.gemini = self._factory(s["gemini_key"], s.get("gemini_model") or "") if s.get("gemini_key") else None
            self.rest_until = 0.0
            self.disabled_reason = ""

    @property
    def external_on(self) -> bool:
        return bool(self.gemini and self.settings.get("external", True) and not self.disabled_reason)

    @property
    def model(self) -> str:
        if self.last_source == "gemini" and self.gemini:
            return self.gemini.model
        return getattr(self.local, "model", "netdoc")

    def _system(self) -> str:
        from ai.netdoc import MODELFILE, modelfile_system
        return modelfile_system(MODELFILE.read_text(encoding="utf-8"))

    def _record(self, source: str, model: str, t0: float, ok: bool, error: str = "", fallback: str = "") -> None:
        if self.on_call is None:
            return
        from ai import usage
        try:
            self.on_call({"purpose": usage.current(), "source": source, "model": model,
                          "ms": int((time.perf_counter() - t0) * 1000), "ok": ok, "error": error[:200],
                          "fallback": fallback})
        except Exception:
            pass                        # 기록 실패가 진단을 막지 않게

    def _skip_reason(self) -> str:
        """Gemini를 건너뛰는 이유 (빈 문자열이면 Gemini를 씀)"""
        if not self.gemini:
            return "키 없음"
        if not self.settings.get("external", True):
            return "외부 AI 꺼짐"
        if self.disabled_reason:
            return self.disabled_reason
        if time.monotonic() < self.rest_until:
            return "잠시 쉬는 중 (" + (self.last_error or "앞 호출 실패")[:60] + ")"
        return ""

    def _try_external(self, fn):
        """기본은 Gemini. 쓸 수 없으면 (None, 이유)를 돌려주고 부르는 쪽이 로컬로"""
        from ai.netdoc import Cancelled
        skip = self._skip_reason()
        if skip:
            return None, skip
        t0 = time.perf_counter()
        model = self.gemini.model or "gemini"
        try:
            r = fn()
            self.last_source, self.last_error = "gemini", ""
            self._record("gemini", (r or {}).get("model") or self.gemini.model or model, t0, True)
            return r, ""
        except Cancelled:
            raise
        except ExternalDown as e:
            self.last_error = str(e)
            if e.kind == "auth":
                self.disabled_reason = "Gemini 키가 맞지 않음"
            else:
                rest = {"net": CONNECT_FAIL_REST_SEC, "busy": BUSY_REST_SEC}.get(e.kind, QUOTA_REST_SEC)
                self.rest_until = time.monotonic() + rest
            why = {"net": "인터넷 연결 안 됨", "quota": "무료 사용량 초과", "auth": "키 오류",
                   "server": "Gemini 서버 오류", "busy": "Gemini 서버 붐빔"}.get(e.kind, "Gemini 응답 오류")
            self._record("gemini", model, t0, False, str(e), "")
            return None, why
        except Exception as e:          # 예상 못 한 오류도 로컬로 넘김 (쉬지는 않음)
            self.last_error = f"{type(e).__name__}: {e}"
            self._record("gemini", model, t0, False, self.last_error, "")
            return None, "Gemini 처리 오류"

    def _local(self, name: str, *a, cancel=None, why: str = "", **kw):
        from ai.netdoc import _kw
        f = getattr(self.local, name)
        t0 = time.perf_counter()
        lm = getattr(self.local, "model", "netdoc")
        try:
            r = f(*a, **kw, **_kw(cancel, f))
        except Exception as e:
            self._record("local", lm, t0, False, f"{type(e).__name__}: {e}", why)
            raise
        self.last_source = "local"
        ok = not (isinstance(r, dict) and r.get("error"))
        self._record("local", (r or {}).get("model") or lm if isinstance(r, dict) else lm, t0, ok,
                     (r or {}).get("error", "") if isinstance(r, dict) else "", why)
        if isinstance(r, dict):
            r.setdefault("source", "local")
        return r

    def chat(self, content: str, num_predict: int | None = None, cancel=None) -> dict:
        if num_predict is not None:      # 예열(1토큰)은 로컬만, 기록하지 않음
            from ai.netdoc import _kw
            f = self.local.chat
            r = f(content, num_predict=num_predict, **_kw(cancel, f))
            if isinstance(r, dict):
                r.setdefault("source", "local")
            return r
        from ai.netdoc import SCHEMA
        r, why = self._try_external(lambda: self.gemini.generate(self._system(), content, SCHEMA, cancel))
        if r is not None:
            return r
        return self._local("chat", content, num_predict=None, cancel=cancel, why=why)

    def chat_custom(self, system: str, content: str, schema: dict, cancel=None, mode: str = "auto",
                    timeout: float = CHAT_TIMEOUT_SEC) -> dict:
        """mode (11/27): auto = Gemini, 안 되면 로컬 / external = Gemini만 (와이파이가 연결돼 있으면 로컬 AI를 쓰지 않음,
        안 되면 ExternalDown) / local = 로컬만 (와이파이가 끊겨 있으면 Gemini를 기다리지 않음). timeout: Gemini를 기다리는 초"""
        if mode != "local":
            r, why = self._try_external(
                lambda: self.gemini.generate(system, content, schema, cancel, timeout=timeout))
            if r is not None:
                return r
            if mode == "external":
                raise ExternalDown(f"Gemini를 쓸 수 없음: {why}", "skip")
        else:
            why = "와이파이 끊김"
        return self._local("chat_custom", system, content, schema, cancel=cancel, why=why)

    # 로컬 AI 관리는 그대로 (인터넷이 끊겼을 때 바로 쓸 수 있게 미리 올려 둔다)
    def available(self) -> dict:
        a = self.local.available()
        if self.external_on:
            return {"running": True, "model": True, "error": "", "external": True, "local": a}
        return a

    def warmup(self) -> float:
        a = self.local.available()
        return self.local.warmup() if a.get("running") and a.get("model") else 0.0

    def sync_model(self) -> str:
        a = self.local.available()
        return self.local.sync_model() if a.get("running") else "same"

    def status(self) -> dict:
        s = self.settings
        return {"external": bool(s.get("external", True)), "has_key": bool(s.get("gemini_key")),
                "key": mask(s.get("gemini_key", "")), "key_from_env": s.get("key_from_env", False),
                "model": self.gemini.model if self.gemini else "", "external_on": self.external_on,
                "resting_sec": max(0, int(self.rest_until - time.monotonic())),
                "disabled_reason": self.disabled_reason, "last_source": self.last_source,
                "last_error": self.last_error[:200]}
