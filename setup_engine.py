"""Prepare the official portable HTTrack engine for SiteCloner."""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENGINE_DIR = ROOT / "bin" / "httrack"
VERSION = "3.52.0"


def ensure_engine(status=print) -> Path:
    executable = ENGINE_DIR / "httrack.exe"
    if executable.is_file():
        return executable
    if platform.system() != "Windows":
        installed = shutil.which("httrack")
        if installed:
            return Path(installed)
        raise RuntimeError("Instale o HTTrack de linha de comando para seu sistema.")
    arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
    filename = f"httrack_{arch}-noinst-{VERSION}.zip"
    url = f"https://download.httrack.com/{filename}"
    status("Preparando o motor de download…")
    ENGINE_DIR.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="engine-", dir=ENGINE_DIR.parent) as tmp:
        staging = Path(tmp)
        archive = staging / filename
        request = urllib.request.Request(url, headers={"User-Agent": "SiteCloner-Setup"})
        with urllib.request.urlopen(request, timeout=60) as response:
            with archive.open("wb") as output:
                shutil.copyfileobj(response, output)
        with archive.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        payload = staging / "payload"
        payload.mkdir()
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                name = Path(member.filename.replace(chr(92), "/")).name
                if member.is_dir() or not name:
                    continue
                if name.lower() == "httrack.exe" or (name.lower().endswith(".dll") and name.lower() != "whttbrowserlogin.dll"):
                    target = payload / name
                    if target.exists():
                        raise RuntimeError(f"Arquivo duplicado no pacote: {name}")
                    with bundle.open(member) as source, target.open("wb") as output:
                        shutil.copyfileobj(source, output)
        if not (payload / "httrack.exe").is_file():
            raise RuntimeError("O pacote oficial não contém o motor de download.")
        (payload / "source.json").write_text(
            json.dumps({"version": VERSION, "url": url, "sha256": digest}, indent=2),
            encoding="utf-8",
        )
        shutil.copyfile(ROOT / "httrack" / "COPYING", payload / "COPYING")
        payload.rename(ENGINE_DIR)
    status("Motor de download pronto.")
    return executable


if __name__ == "__main__":
    print(ensure_engine())
