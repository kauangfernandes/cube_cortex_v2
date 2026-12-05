# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH)
datas = [
    (str(root / "app" / "templates"), "app/templates"),
    (str(root / "app" / "static"), "app/static"),
]
if (root / ".env").is_file():
    datas.append((str(root / ".env"), "."))

binaries = []
hiddenimports = ["sqlite3", "app.services.youtube_chat_stream"]
for package in ("faster_whisper", "ctranslate2", "onnxruntime", "av", "cv2", "yt_dlp"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports

a = Analysis(
    [str(root / "run.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="CubeCortexV2",
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, name="CubeCortexV2")
