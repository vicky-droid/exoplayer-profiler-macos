# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the ExoProfiler Mac app.

Version is read from ./VERSION so bumping the release is a one-line change.
Build with:  ./build_app.sh
"""
import os
import shutil

_spec_dir = os.path.dirname(os.path.abspath(SPEC)) if "SPEC" in globals() else os.getcwd()
try:
    with open(os.path.join(_spec_dir, "VERSION")) as _f:
        APP_VERSION = _f.read().strip() or "0.0.0"
except OSError:
    APP_VERSION = "0.0.0"


def _find_adb_for_bundle():
    """Find adb on the build machine; it is optional for file-only use."""
    configured = os.environ.get("EXOPROFILER_ADB_PATH")
    candidates = [configured] if configured else []
    path_adb = shutil.which("adb")
    if path_adb:
        candidates.append(path_adb)

    for sdk_root in (os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME")):
        if sdk_root:
            candidates.append(os.path.join(sdk_root, "platform-tools", "adb"))

    candidates.extend([
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
        os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
        "/usr/local/bin/adb",
        "/opt/homebrew/bin/adb",
    ])

    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


_adb_binary = _find_adb_for_bundle()
if _adb_binary:
    print(f"Bundling adb from {_adb_binary}")
else:
    print("adb not found; building without bundled adb (live ADB mode requires adb on PATH)")

_datas = [
    ("dashboard", "dashboard"),
    ("assets", "assets"),
    ("bridge", "bridge"),
    ("VERSION", "."),
]
if _adb_binary:
    _datas.append((_adb_binary, "resources/adb"))

a = Analysis(
    ["app.py"],
    pathex=[_spec_dir],
    binaries=[],
    datas=_datas,
    hiddenimports=["websockets", "webview", "bridge"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ExoProfiler",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed .app: no terminal window on double-click
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ExoProfiler",
)
app = BUNDLE(
    coll,
    name="ExoProfiler.app",
    icon=os.path.join(_spec_dir, "assets", "ExoProfiler.icns"),
    bundle_identifier="com.exoplayer.profiler",
    info_plist={
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "CFBundleDisplayName": "ExoProfiler",
        "NSHighResolutionCapable": "True",
    },
)
