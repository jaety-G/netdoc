"""netdoc(로컬 LLM) 진단.

흐름: 검사 결과 한 줄 요약 → Ollama /api/chat (JSON 스키마 강제) → 검증 → 실패 시 2회 재시도 → 그래도 실패면 ok=False
(호출한 쪽이 규칙 진단으로 대체한다)

검증
- 형식: 필수 칸, 자료형, status 값 → 어기면 재시도
- 처방: 카탈로그에 없는 ID 제거, 최대 3개, 대상 검사가 모두 정상인 처방 제거
- 근거: 입력에 없는 검사 번호를 근거로 들면 경고 (AI 설명 오류 집계용)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import netdoc_paths
from checks.models import Finding, Status
from checks.summary import llm_text
from prescriptions.catalog import CATALOG as RX
from prescriptions.catalog import applicable

OLLAMA_URL = "http://127.0.0.1:11434"
MODEL = "netdoc"
KEEP_ALIVE = "30m"          # 모델을 메모리에 올려 둔다 (CPU에서 다시 올리는 데 수 초)
TIMEOUT_SEC = 180
RETRIES = 2                 # 형식 오류 시 재시도 횟수 (총 3번 시도)
THINK = False               # qwen 계열 생각 모드 끔: CPU에서 답이 몇 배 길어짐

SCHEMA = json.loads((netdoc_paths.AI_DIR / "schema.json").read_text(encoding="utf-8"))
MODELFILE = netdoc_paths.AI_DIR / "Modelfile"


def modelfile_system(text: str) -> str:
    m = re.search(r'SYSTEM\s+"""(.*?)"""', text, re.S)
    return m.group(1).strip() if m else ""


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


def find_ollama() -> str | None:
    exe = shutil.which("ollama")
    if exe:
        return exe
    cand = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
    return cand if os.path.isfile(cand) else None
REQUIRED = SCHEMA["required"]
STATUSES = {"정상", "주의", "문제"}
_CID = re.compile(r"C(0[1-9]|10)")

# 예열용 입력: 시스템 지시문·예시를 미리 읽혀 두면 첫 진단에서 약 17초가 줄어든다
WARMUP_TEXT = "C01 어댑터: 정상, 켜짐\nC02 와이파이: 정상, 연결됨, 신호 88%, 5GHz"


class LLMUnavailable(Exception):
    """Ollama가 꺼져 있거나 모델이 없음 - 재시도해도 소용없는 오류."""


class OllamaClient:
    def __init__(self, url: str = OLLAMA_URL, model: str = MODEL, timeout: int = TIMEOUT_SEC):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.think_supported = THINK is not None
        # 시스템 프록시를 쓰지 않는다: F03(잘못된 프록시) 고장 중에도 127.0.0.1의 Ollama에 닿아야 함
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url + path, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:300]
            raise urllib.error.HTTPError(e.url, e.code, detail, e.headers, None)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            raise LLMUnavailable(f"Ollama에 연결할 수 없음 ({self.url}): {e}")

    def available(self) -> dict:
        try:
            tags = self._request("/api/tags", timeout=3)
        except LLMUnavailable as e:
            return {"running": False, "model": False, "error": str(e)}
        names = [m.get("name", "") for m in tags.get("models", [])]
        has = any(n == self.model or n.startswith(self.model + ":") for n in names)
        return {"running": True, "model": has,
                "error": "" if has else f"'{self.model}' 모델이 없음: ollama create {self.model} -f ai\\Modelfile"}

    def chat(self, content: str, num_predict: int | None = None) -> dict:
        body = {"model": self.model, "messages": [{"role": "user", "content": content}], "stream": False,
                "format": SCHEMA, "keep_alive": KEEP_ALIVE}
        if num_predict is not None:
            body["options"] = {"num_predict": num_predict}
        if self.think_supported:
            body["think"] = THINK
        try:
            return self._request("/api/chat", body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise LLMUnavailable(f"'{self.model}' 모델이 없음")
            if self.think_supported and "think" in str(e.msg).lower():
                self.think_supported = False  # 이 모델은 think 옵션을 모름 → 빼고 다시
                body.pop("think", None)
                return self._request("/api/chat", body)
            raise

    def chat_custom(self, system: str, content: str, schema: dict) -> dict:
        """Modelfile 지시문 대신 다른 지시문으로 (B 모드 시도 순서 등)"""
        body = {"model": self.model, "messages": [{"role": "system", "content": system},
                                                  {"role": "user", "content": content}],
                "stream": False, "format": schema, "keep_alive": KEEP_ALIVE}
        if self.think_supported:
            body["think"] = THINK
        return self._request("/api/chat", body)

    def model_up_to_date(self) -> bool | None:
        """설치된 netdoc 모델의 지시문이 ai/Modelfile과 같은가. 알 수 없으면 None."""
        try:
            info = self._request("/api/show", {"model": self.model, "name": self.model}, timeout=10)
        except urllib.error.HTTPError as e:
            # Ollama는 켜져 있는데 netdoc 모델이 아직 없음 (팀원 PC 처음 실행) → 만들어야 함
            return False if e.code == 404 else None
        except Exception:
            return None
        system = info.get("system") or modelfile_system(info.get("modelfile", ""))
        want = modelfile_system(MODELFILE.read_text(encoding="utf-8"))
        return _norm(system) == _norm(want)

    def sync_model(self) -> str:
        """Modelfile이 바뀌었으면 'ollama create'로 netdoc 모델을 다시 만든다 (새 원인·처방을 AI에 알려 주기)."""
        if self.model_up_to_date() is not False:
            return "same"
        exe = find_ollama()
        if not exe:
            return "no_cli"
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        p = subprocess.run([exe, "create", self.model, "-f", str(MODELFILE)], capture_output=True, timeout=600,
                           cwd=str(MODELFILE.parent), **kw)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout).decode("utf-8", errors="replace")[-300:])
        return "updated"

    def warmup(self) -> float:
        t = time.perf_counter()
        self.chat(WARMUP_TEXT, num_predict=1)
        return time.perf_counter() - t


# ---------------------------------------------------------------- 검증
def _cid(x) -> str:
    m = _CID.search(str(x))
    return m.group(0) if m else ""


def _cids(xs) -> list[str]:
    out = []
    for x in xs if isinstance(xs, list) else []:
        c = _cid(x)
        if c and c not in out:
            out.append(c)
    return out


def extract_json(text: str) -> dict:
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise ValueError("JSON이 없음")
        return json.loads(m.group(0))


STEP_KO = {"fixed": "해결됨", "no_effect": "효과 없음", "rolled_back": "효과 없어 되돌림", "failed": "실패",
           "skipped": "적용 안 함", "enabled": "켜짐", "guide": "안내", "report": "신고서", "reboot": "재부팅 필요"}


SPEED_SYSTEM = (
    "너는 노트북 와이파이 속도를 올리는 순서를 정하는 도우미다. 측정값과 병목을 보고, 후보 처방 중 효과가 클 것부터 "
    "순서를 정한다. 후보에 없는 ID는 쓰지 않는다. 신호가 약하거나 더 센 공유기가 있으면 공유기 옮기기, 2.4GHz면 5GHz 우선, "
    "절전이 켜져 있으면 절전 끄기가 보통 효과가 크다. JSON 하나만 출력한다: {\"order\": [ID...], \"reason\": \"한 문장\"}"
)


PROBE_SYSTEM = (
    "너는 노트북 네트워크 고장의 원인을 가리는 조사관이다. 검사 결과만으로는 원인이 확실하지 않다. "
    "원인 후보를 2~3개 세우고, 그 후보들을 가장 잘 가를 추가 검사를 목록에서 1~3개 고른다. 목록에 없는 ID는 쓰지 않는다. "
    "웹이 일부만 안 되면 sites와 firewall, 공유기 다음에서 끊기면 path, 일부 사이트만 느리거나 안 열리면 mtu, "
    "주소 찾기가 이상하면 dns가 보통 도움이 된다. "
    "JSON 하나만 출력한다: {\"hypotheses\": [\"후보 한 문장\"...], \"probes\": [ID...], \"why\": \"한 문장\"}"
)


def plan_probes(text: str, catalog: str, ids: list[str], client: "OllamaClient") -> dict | None:
    """AI 정밀 진단 1단계: 원인 후보와 추가 검사. 실패하면 None (추가 검사 없이 판단)."""
    schema = {"type": "object", "properties": {
        "hypotheses": {"type": "array", "items": {"type": "string"}},
        "probes": {"type": "array", "items": {"type": "string", "enum": ids}},
        "why": {"type": "string"}}, "required": ["hypotheses", "probes", "why"]}
    try:
        resp = client.chat_custom(PROBE_SYSTEM, f"{text}\n\n[추가 검사 목록]\n{catalog}", schema)
        obj = extract_json((resp.get("message") or {}).get("content", ""))
    except Exception:
        return None
    probes = [str(x).strip().lower() for x in obj.get("probes") or [] if str(x).strip().lower() in ids]
    if not probes:
        return None
    return {"hypotheses": [str(h).strip() for h in obj.get("hypotheses") or [] if str(h).strip()][:3],
            "probes": list(dict.fromkeys(probes))[:3], "why": str(obj.get("why") or "").strip()}


def plan_speed(facts: str, cands: list[str], client: "OllamaClient") -> dict | None:
    """B 모드: 시도 순서. 실패하면 None (규칙 순서로)."""
    schema = {"type": "object", "properties": {"order": {"type": "array", "items": {"type": "string", "enum": cands}},
                                                "reason": {"type": "string"}}, "required": ["order", "reason"]}
    lines = [facts, "", "[후보]"] + [f"{c} {RX[c].name}" for c in cands]
    try:
        resp = client.chat_custom(SPEED_SYSTEM, "\n".join(lines), schema)
        obj = extract_json((resp.get("message") or {}).get("content", ""))
    except Exception:
        return None
    order = [str(x).strip().upper() for x in obj.get("order") or [] if str(x).strip().upper() in cands]
    return {"order": list(dict.fromkeys(order)), "reason": str(obj.get("reason") or "").strip()} if order else None


def history_text(history: list[dict]) -> str:
    """자동 모드(A)에서 앞 라운드에 시도한 처방과 결과. AI가 같은 처방을 다시 고르지 않고 다른 원인을 찾게 한다."""
    if not history:
        return ""
    lines = ["", "[이미 시도한 처방]"]
    for h in history:
        name = RX[h["rx"]].name if h["rx"] in RX else h["rx"]
        msg = (h.get("message") or "").replace("\n", " ")[:90]
        lines.append(f"- {h['rx']} {name}: {STEP_KO.get(h.get('status'), h.get('status'))}" + (f" ({msg})" if msg else ""))
    return "\n".join(lines)


def validate(obj, findings: list[Finding], exclude=()) -> tuple[dict, list[str]]:
    """형식 오류는 ValueError(재시도 대상), 내용 문제는 고쳐서 경고로 돌려준다.
    exclude: 이미 시도한 처방 (자동 모드 다음 라운드) → 다시 고르면 뺀다."""
    if not isinstance(obj, dict):
        raise ValueError("JSON 객체가 아님")
    missing = [k for k in REQUIRED if k not in obj]
    if missing:
        raise ValueError(f"필수 칸 없음: {missing}")
    if obj["status"] not in STATUSES:
        raise ValueError(f"status 값 오류: {obj['status']!r}")
    for k in ("evidence", "consequences", "prescriptions"):
        if not isinstance(obj[k], list):
            raise ValueError(f"{k}가 목록이 아님")

    st = {f.id: f.status for f in findings if f.status != Status.ERROR}
    by_id = {f.id: f for f in findings}
    bad = {cid for cid, s in st.items() if s in (Status.PROBLEM, Status.WARNING)}
    warnings: list[str] = []

    root = _cid(obj["root_cause_check"])
    evidence, consequences = _cids(obj["evidence"]), _cids(obj["consequences"])
    for c in [root] + evidence + consequences:
        if c and c not in st:
            warnings.append(f"근거로 든 {c}는 검사 결과에 없음")
    if root and root in st and root not in bad:
        warnings.append(f"뿌리 원인으로 지목한 {root}는 정상인 검사")

    rx: list[str] = []
    for p in obj["prescriptions"]:
        p = str(p).strip().upper()
        if p not in RX:
            warnings.append(f"카탈로그에 없는 처방 {p} 제거")
            continue
        if p in rx:
            continue
        if p in exclude:
            warnings.append(f"{p} {RX[p].name}: 이미 시도한 처방이라 제거")
            continue
        if not set(RX[p].targets) & bad:
            warnings.append(f"{p} {RX[p].name}: 고칠 대상({', '.join(RX[p].targets)})이 모두 정상이라 제거")
            continue
        ok, why = applicable(p, by_id)
        if not ok:
            warnings.append(f"{p} {RX[p].name}: {why}, 제거")
            continue
        rx.append(p)
    if len(rx) > 3:
        warnings.append(f"처방이 {len(rx)}개라 앞의 3개만 사용")
        rx = rx[:3]
    if obj["status"] == "정상" and rx:
        warnings.append("정상이라고 하면서 처방을 제안함")

    result = {
        "status": obj["status"], "title": str(obj["title"]).strip(), "root_cause_check": root,
        "cause": str(obj["cause"]).strip(), "evidence": evidence, "consequences": consequences,
        "fixable": bool(obj["fixable"]), "prescriptions": rx, "explain": str(obj["explain"]).strip(),
        "source": "llm",
    }
    return result, warnings


def _stats(resp: dict) -> dict:
    ns = 1e9
    pe, ev = resp.get("prompt_eval_duration") or 0, resp.get("eval_duration") or 0
    n_out = resp.get("eval_count") or 0
    return {
        "total_sec": round((resp.get("total_duration") or 0) / ns, 1),
        "load_sec": round((resp.get("load_duration") or 0) / ns, 1),
        "prompt_tokens": resp.get("prompt_eval_count") or 0,
        "prompt_sec": round(pe / ns, 1),
        "output_tokens": n_out,
        "output_sec": round(ev / ns, 1),
        "tokens_per_sec": round(n_out / (ev / ns), 1) if ev else None,
    }


def diagnose(findings: list[Finding], client: OllamaClient | None = None, retries: int = RETRIES,
             history: list[dict] | None = None, extra: str = "") -> dict:
    """반환: {ok, result, warnings, attempts, errors, duration_ms, raw, stats, input}
    history: 자동 모드에서 이미 시도한 처방 [{rx, status, message}] → 입력에 붙이고, 같은 처방은 결과에서 뺀다."""
    client = client or OllamaClient()
    text = llm_text(findings) + extra + history_text(history or [])   # extra: AI 정밀 진단의 [추가 검사] 결과
    tried = {h["rx"] for h in history or []}
    t0 = time.perf_counter()
    errors: list[str] = []
    raw = ""
    for attempt in range(1, retries + 2):
        try:
            resp = client.chat(text)
        except LLMUnavailable as e:
            return {"ok": False, "error": str(e), "errors": errors + [str(e)], "attempts": attempt,
                    "duration_ms": int((time.perf_counter() - t0) * 1000), "raw": raw, "input": text}
        except Exception as e:  # HTTP 500 등 - 재시도
            errors.append(f"{attempt}회차: {type(e).__name__}: {e}")
            continue
        raw = (resp.get("message") or {}).get("content", "")
        try:
            result, warnings = validate(extract_json(raw), findings, exclude=tried)
        except (ValueError, json.JSONDecodeError) as e:
            errors.append(f"{attempt}회차 형식 오류: {e}")
            continue
        return {"ok": True, "result": result, "warnings": warnings, "attempts": attempt, "errors": errors,
                "duration_ms": int((time.perf_counter() - t0) * 1000), "raw": raw, "stats": _stats(resp),
                "model": client.model, "input": text}
    return {"ok": False, "error": f"형식 오류 {retries + 1}회, 규칙 판정으로 대체", "errors": errors,
            "attempts": retries + 1, "duration_ms": int((time.perf_counter() - t0) * 1000), "raw": raw, "input": text}
