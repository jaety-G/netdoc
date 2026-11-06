"""C01 어댑터: 와이파이 어댑터가 있고 켜져 있는가."""
from .models import Finding, Status, error_finding

ID, NAME = "C01", "어댑터"


PROBLEM_CODES = {10: "장치를 시작할 수 없음", 18: "드라이버 다시 설치 필요", 22: "사용 안 함", 28: "드라이버 없음",
                 31: "드라이버를 읽지 못함", 43: "장치가 문제를 보고함", 45: "장치 연결 안 됨"}


def collect(env, ctx: dict) -> dict:
    return {"adapter": ctx.get("adapter"), "pnp": ctx.get("pnp", []), "ctx_error": ctx.get("ctx_error", "")}


def _pnp(raw: dict) -> dict | None:
    bad = [p for p in (raw.get("pnp") or []) if int(p.get("problem") or 0) != 0]
    return bad[0] if bad else None


def judge(raw: dict) -> Finding:
    if raw.get("ctx_error"):
        return error_finding(ID, NAME, raw["ctx_error"])
    a = raw.get("adapter")
    bad = _pnp(raw)
    if bad:
        code = int(bad.get("problem") or 0)
        what = PROBLEM_CODES.get(code, "장치 오류")
        m = {"present": True, "enabled": code != 22, "pnp_disabled": code == 22, "driver_error": code if code != 22 else 0,
             "name": bad.get("name")}
        summary = "꺼짐 (장치 관리자에서 사용 안 함)" if code == 22 else f"드라이버 오류 (코드 {code}, {what})"
        return Finding(ID, NAME, Status.PROBLEM, summary, evidence=f"{bad.get('name')}: 상태 {bad.get('status')}, 문제 코드 {code}",
                       metrics=m)
    if not a:
        return Finding(ID, NAME, Status.PROBLEM, "없음, 와이파이 어댑터를 찾지 못함",
                       evidence="Get-NetAdapter 목록에 무선(802.11) 어댑터가 없음. 장치 관리자에서 드라이버 확인 필요",
                       metrics={"present": False})
    status = (a.get("status") or "").lower()
    admin = (a.get("admin_status") or "").lower()
    m = {"present": True, "name": a.get("name"), "desc": a.get("desc"), "status": a.get("status"),
         "driver_version": a.get("driver_version"), "driver_date": a.get("driver_date")}
    ev = f"{a.get('name')} / {a.get('desc')} / 상태 {a.get('status')}, 드라이버 {a.get('driver_version')} ({a.get('driver_date')})"
    if status == "disabled" or admin == "down":
        return Finding(ID, NAME, Status.PROBLEM, "꺼짐 (어댑터 사용 안 함)", evidence=ev, metrics=m | {"enabled": False})
    if status == "not present":
        return Finding(ID, NAME, Status.PROBLEM, "없음 (장치 인식 안 됨)", evidence=ev, metrics=m | {"enabled": False})
    return Finding(ID, NAME, Status.NORMAL, "켜짐", evidence=ev, metrics=m | {"enabled": True})
