# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from shutil import copyfile
from PyInstaller.utils.hooks import copy_metadata, collect_data_files, collect_submodules

root = Path(SPECPATH).resolve()
project_root = root.parent
if Path(DISTPATH).resolve() != project_root or not Path(workpath).resolve().is_relative_to(root / "build"):
    raise SystemExit("Use COMPILAR.cmd na pasta do código-fonte; a saída fica na pasta SiteCloner ao lado dela.")

a = Analysis(
    [str(root / "sitecloner.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "bin" / "httrack"), "bin/httrack"),
        (str(root / "httrack" / "COPYING"), "."),
        (str(root / "assets"), "assets"),
    ] + [(str(folder), "bin/playwright/" + folder.name) for folder in (root / "bin/playwright").glob("chromium_headless_shell-*")] + copy_metadata("tree-sitter") + copy_metadata("tree-sitter-javascript") + collect_data_files("customtkinter") + copy_metadata("customtkinter") + copy_metadata("darkdetect") + copy_metadata("Pillow") + copy_metadata("playwright") + copy_metadata("jsbeautifier") + collect_data_files("playwright"),
    hiddenimports=["playwright.sync_api", "jsbeautifier", "greenlet"] + collect_submodules("jsbeautifier", filter=lambda name: ".tests" not in name),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# Package only runtime data and retain the separate user guide.
def is_runtime_data(entry):
    target = Path(entry[0])
    parts = {part.lower() for part in target.parts}
    name = target.name.lower()
    return not (
        target.suffix.lower() == '.md'
        or parts.intersection({'skills', 'tests', '__pycache__', '.github', '.git'})
        or name.startswith('tcltest-')
    )

a.datas = [entry for entry in a.datas if is_runtime_data(entry)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="SiteCloner", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False,
    icon=str(root / "assets" / "sitecloner.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="SiteCloner")

# Keep the client instructions beside the executable on every build.
copyfile(root / "cliente-LEIA-ME.txt", Path(DISTPATH) / "SiteCloner" / "LEIA-ME.txt")
