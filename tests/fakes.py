"""테스트용 가짜 Ollama."""
import json


class FakeLLM:
    model = "netdoc"

    def __init__(self, replies=None, running=True, has_model=True, delay=0.0):
        self.replies = list(replies or [])
        self.running = running
        self.has_model = has_model
        self.calls = []
        self.delay = delay

    def available(self):
        return {"running": self.running, "model": self.has_model, "error": "" if self.has_model else "모델 없음"}

    def warmup(self):
        return 0.01

    def sync_model(self):
        return "same"

    def chat(self, content, num_predict=None):
        import time
        self.calls.append(content)
        if self.delay:
            time.sleep(self.delay)
        r = self.replies.pop(0) if self.replies else GOOD_F01
        if isinstance(r, Exception):
            raise r
        text = r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
        return {"message": {"content": text}, "total_duration": 31e9, "prompt_eval_count": 120,
                "prompt_eval_duration": 4e9, "eval_count": 110, "eval_duration": 18e9}


GOOD_F01 = {"status": "문제", "title": "DNS 설정 오류", "root_cause_check": "C06",
            "cause": "수동 DNS 1.2.3.4가 응답하지 않습니다.", "evidence": ["C06"], "consequences": ["C07"],
            "fixable": True, "prescriptions": ["P02", "P01"], "explain": "DNS를 자동으로 바꾸면 돼요."}
