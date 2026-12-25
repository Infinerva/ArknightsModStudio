# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build specification for 方舟模组工坊 V1.2.0 (Diffraction Foil)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

project_root = Path(SPECPATH).resolve()

datas = [
    # 6 bundled custom fonts + custom app icon
    (str(project_root / "assets" / "fonts"), "assets/fonts"),
    (str(project_root / "assets" / "app_icon.ico"), "assets"),
    # Offline operator, skin, archive, voice subtitle, operator kit, and home UI databases (NEVER settings.json!)
    (str(project_root / "data" / "characters.json"), "data"),
    (str(project_root / "data" / "skin_table.json"), "data"),
    (str(project_root / "data" / "handbook_info_table.json"), "data"),
    (str(project_root / "data" / "charword_table.json"), "data"),
    (str(project_root / "data" / "operator_kit_table.json"), "data"),
    (str(project_root / "data" / "home_meta_table.json"), "data"),
]
binaries = []
hiddenimports = [
    "lz4",
    "lz4.block",
    "etcpak",
    "texture2ddecoder",
    "PIL._tkinter_finder",
    "winsound",
    "pycaw",
    "pycaw.pycaw",
    "comtypes",
]

for pkg in ("UnityPy", "fmod_toolkit", "archspec", "pycaw", "comtypes"):
    p_datas, p_bins, p_hidden = collect_all(pkg)
    datas += p_datas
    binaries += p_bins
    hiddenimports += p_hidden

excludes = [
    "tkinter",
    "unittest",
    "pytest",
    "matplotlib",
    "scipy",
    "pandas",
    "IPython",
    "notebook",
    "PyQt5.QtWebEngine",
    "PyQt5.QtWebEngineCore",
    "PyQt5.QtWebEngineWidgets",
    "PyQt5.QtQml",
    "PyQt5.QtQuick",
    "PyQt5.QtQuickWidgets",
    "PyQt5.QtBluetooth",
    "PyQt5.QtNfc",
    "PyQt5.QtPositioning",
    "PyQt5.QtLocation",
    "PyQt5.QtSensors",
    "PyQt5.QtSerialPort",
    "PyQt5.QtSql",
    "PyQt5.QtTest",
    "PyQt5.QtMultimedia",
    "PyQt5.QtMultimediaWidgets",
    "PyQt5.QtDesigner",
    "PyQt5.QtHelp",
    "PyQt5.QtOpenGL",
    "PyQt5.QtPrintSupport",
    "PyQt5.QtXml",
    "PyQt5.QtXmlPatterns",
]

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="方舟模组工坊_V1.2",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project_root / "assets" / "app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="方舟模组工坊_V1.2.0",
)
