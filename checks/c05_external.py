"""C05 외부 ping: 공유기 너머 인터넷(8.8.8.8)까지."""
from . import config
from .c04_gateway import _ping_args, ping_finding
from .models import Finding, Status
from .util import ping_stats

ID, NAME = "C05", "외부 ping"


# 8.8.8.8은 기준 정보 없이 알 수 있으니 기준 정보 수집과 동시에 시작 (실측: 검사 시간 중 ping이 가장 김)
PREFETCH = (("ping", _ping_args(config.EXTERNAL_TARGET)),)


def collect(env, ctx: dict) -> dict:
    primary = env.cmd("ping", **_ping_args(config.EXTERNAL_TARGET)).data
    fallback = None
    if ping_stats(primary)["received"] == 0:
        fallback = env.cmd("ping", **_ping_args(config.EXTERNAL_FALLBACK, config.FALLBACK_COUNT)).data
    return {"target": config.EXTERNAL_TARGET, "ping": primary,
            "fallback_target": config.EXTERNAL_FALLBACK, "fallback": fallback}


def judge(raw: dict) -> Finding:
    st = ping_stats(raw.get("ping"))
    target = raw.get("target", config.EXTERNAL_TARGET)
    if st["received"] == 0 and raw.get("fallback"):
        fb = ping_stats(raw["fallback"])
        if fb["received"] > 0:
            # 8.8.8.8만 막힌 망: 인터넷은 되므로 주의로 낮춘다
            return Finding(ID, NAME, Status.WARNING,
                           f"{target} 응답 없음, {raw.get('fallback_target')} 손실 {fb['loss_pct']:g}%",
                           evidence=f"{target}만 막힌 것으로 보임 (망에서 차단 가능)",
                           metrics=st | {"target": target, "fallback": fb})
    f = ping_finding(ID, NAME, target, st)
    if st["received"] == 0:
        f.summary = "손실 100%, 전부 실패"
        if raw.get("fallback"):
            f.evidence += f", {raw.get('fallback_target')}도 응답 없음"
    return f
