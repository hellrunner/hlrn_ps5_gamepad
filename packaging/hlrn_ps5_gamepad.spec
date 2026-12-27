# PyInstaller recipe: one windowed exe. Run through build.ps1.
import os
ROOT = os.path.dirname(SPECPATH)
ASSETS = os.path.join(ROOT, "ps5joystick", "app", "assets")
# Qt parts the program never touches
SKIP_PY = ["numpy", "PIL", "tkinter", "unittest", "pydoc", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf",
           "PySide6.QtWebEngineCore", "PySide6.QtOpenGL"]
SKIP_DLL = ("opengl32sw", "qt6quick", "qt6qml", "qt6pdf", "qt6virtualkeyboard", "qt6opengl", "d3dcompiler")

a = Analysis([os.path.join(ROOT, "run_app.pyw")], pathex=[ROOT],
             datas=[(os.path.join(ASSETS, f), "ps5joystick/app/assets") for f in os.listdir(ASSETS) if f.endswith((".png", ".ico"))],
             hiddenimports=["ps5joystick.core.audio_test"], excludes=SKIP_PY)
a.binaries = [b for b in a.binaries if not os.path.basename(b[0]).lower().startswith(SKIP_DLL)]
a.datas = [d for d in a.datas if "translations" not in d[0].replace("\\", "/").split("/") or "qtbase_ru" in d[0]]
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name="hlrn_ps5_gamepad", console=False, upx=False,
          icon=os.path.join(ASSETS, "icon.ico"))
