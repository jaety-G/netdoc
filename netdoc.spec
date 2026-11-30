# -*- mode: python ; coding: utf-8 -*-
# NetDoc.exe 빌드 설정 (PyInstaller).  사용: build.bat  또는  pyinstaller --noconfirm --clean netdoc.spec
#
# - 한 파일 exe. 실행하면 임시 폴더에 풀려서 돈다 (첫 실행 2~5초).
# - 관리자 권한 매니페스트(uac_admin): 실행할 때 Windows가 권한을 묻는다. 네트워크 설정을 읽고 고치려면 필요.
# - 콘솔 창을 남긴다: 서버 주소·기록 위치가 보이고, 창을 닫으면 넷닥이 꺼진다.
# - 기록(runs, netdoc.db)은 exe 옆 NetDoc_data 폴더에 쌓인다 (netdoc_paths.py).
import sys

from PyInstaller.utils.hooks import collect_submodules

datas = [
    ("checks/ps/*.ps1", "checks/ps"),
    ("prescriptions/ps/*.ps1", "prescriptions/ps"),
    ("web/index.html", "web"),
    ("web/app.js", "web"),
    ("web/style.css", "web"),
    ("web/chat.js", "web"),
    ("web/chat.css", "web"),
    ("web/theme-*.css", "web"),
    ("web/fonts/*", "web/fonts"),
    ("ai/schema.json", "ai"),
    ("assist/campus_model.json", "assist"),
    ("ai/Modelfile", "ai"),
]

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("checks")
    + collect_submodules("server")
    + collect_submodules("prescriptions")
    + collect_submodules("assist")
    + collect_submodules("modes")
    + ["ai.netdoc", "ai.gemini", "ai.usage", "ai.tape", "gateway.readonly", "gateway.write", "storage.db"]
)

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "_pytest", "tests", "IPython", "matplotlib", "numpy", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)

win = sys.platform == "win32"
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="NetDoc",
    console=True,
    uac_admin=win,
    icon="assets/netdoc.ico" if win else None,
    version="assets/version_info.txt" if win else None,
    upx=False,
    strip=False,
    debug=False,
    runtime_tmpdir=None,
)
