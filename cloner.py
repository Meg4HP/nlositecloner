"""Download policy and background execution for SiteCloner."""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import threading
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from setup_engine import ensure_engine
from charset_fix import fix_output_charsets
from site_audit import write_report
from session_cookies import CookieSession, parse_cookies

# Official reduced Chrome Android UA format; stable Chrome 154, checked 2026-10-05.
# https://www.chromium.org/updates/ua-reduction/
# https://chromereleases.googleblog.com/2026/09/
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/154.0.0.0 Mobile Safari/537.36"
)
ENGINE_FILES = {
    "hts-log.txt", "hts-err.txt", "cookies.txt", "hts-in_progress.lock",
    "hts-stop.lock", "hts-abort.lock", "hts-paused.lock", "hts-ioinfo.txt",
    ".sitecloner.json", ".sitecloner-output.log",
}


TRACKER_RULES = (
    "-connect.facebook.net/*", "-*.facebook.net/*",
    "-facebook.com/tr", "-facebook.com/tr?*", "-facebook.com/tr/*",
    "-*.facebook.com/tr", "-*.facebook.com/tr?*", "-*.facebook.com/tr/*",
    "-google-analytics.com/*", "-*.google-analytics.com/*",
    "-googletagmanager.com/*", "-*.googletagmanager.com/*",
    "-analytics.google.com/*", "-doubleclick.net/*", "-*.doubleclick.net/*",
    "-googleadservices.com/*", "-*.googleadservices.com/*",
    "-bat.bing.com/*", "-analytics.tiktok.com/*",
    "-static.hotjar.com/*", "-script.hotjar.com/*",
)


def normalize_url(value: str) -> str:
    value = value.strip()
    if not value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("Cole um endereço de site válido, sem espaços.")
    if "://" not in value:
        value = "https://" + value
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
    except ValueError as exc:
        raise ValueError("O endereço ou a porta do site é inválido.") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not host:
        raise ValueError("Use um endereço http:// ou https://.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Use um link sem usuário ou senha no endereço.")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("O domínio do site é inválido.") from exc
    # Scan rules interpret wildcard characters, so only literal hostnames are safe.
    if not re.fullmatch(r"[a-z0-9.-]+", host) or ".." in host:
        raise ValueError("Use um domínio ou endereço IPv4 válido.")
    default_port = 80 if parsed.scheme.lower() == "http" else 443
    authority = host + (f":{port}" if port is not None and port != default_port else "")
    return urlunsplit((parsed.scheme.lower(), authority, parsed.path or "/", parsed.query, ""))


@dataclass(frozen=True)
class DownloadSettings:
    url: str
    folder: Path
    user_agent: str = DEFAULT_USER_AGENT
    preserve_external: bool = True
    block_trackers: bool = True
    detect_frameworks: bool = False
    cookies_text: str = field(default="", repr=False)

    @cached_property
    def cookie_session(self):
        return CookieSession(self.cookies_text, self.url)

    def validated(self) -> "DownloadSettings":
        url = normalize_url(self.url)
        if self.detect_frameworks:
            original = self.url.strip()
            fragment = urlsplit(original if "://" in original else "https://" + original).fragment
            if fragment:
                parts = urlsplit(url)
                url = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, fragment))
        user_agent = self.user_agent.strip()
        if not user_agent or any(ord(c) < 32 for c in user_agent):
            raise ValueError("Preencha um user agent válido, em uma única linha.")
        if not self.folder.is_absolute():
            raise ValueError("Escolha uma pasta de destino com caminho completo.")
        folder = self.folder.resolve()
        # HTTrack -O uses commas to separate mirror and cache directories.
        if "," in str(folder):
            raise ValueError("Escolha uma pasta cujo caminho não contenha vírgulas.")
        if folder.exists() and not folder.is_dir():
            raise ValueError("O destino precisa ser uma pasta.")
        parse_cookies(self.cookies_text, url)
        return DownloadSettings(url, folder, user_agent, self.preserve_external, self.block_trackers, self.detect_frameworks, self.cookies_text)


def prepare_destination(settings: DownloadSettings) -> None:
    folder = settings.folder
    if folder.exists() and any(folder.iterdir()):
        if settings.cookies_text.strip():
            raise ValueError("Para usar cookies de sessão, escolha uma pasta vazia.")
        # The engine's own command file identifies an interrupted download;
        # the app needs no additional JSON marker.
        try:
            first = (folder / "hts-cache" / "doit.log").read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()[0]
            old_host = urlsplit(first.lstrip('"').split()[0]).netloc
            same_site = old_host == urlsplit(settings.url).netloc
        except (OSError, ValueError, IndexError):
            same_site = False
        if not same_site:
            raise ValueError("Escolha uma pasta vazia ou um download interrompido deste mesmo site.")
    folder.mkdir(parents=True, exist_ok=True)


def build_command(executable: Path, settings: DownloadSettings,
                  mirror: Path | None = None, logs: Path | None = None) -> list[str]:
    settings = settings.validated()
    output = str(mirror or settings.folder)
    if logs is not None:
        output += "," + str(logs)
    command = [
        str(executable), settings.url, "--mirror", "--quiet",
        "--path", output, "--user-agent", settings.user_agent,
        "--can-go-up-and-down", "--stay-on-same-address", "--depth=9999",
        "--ext-depth=0", "--keep-links=0", "--long-names=1", "-%t",
        "--urlhack=0", "--cache=2", "--purge-old=0", "--index=0", "--footer", "",
        "--sockets=4", "--timeout=30", "--retries=2", "--robots=2",
        "--keep-alive", "--generate-errors=0", "--display=0", "--file-log",
    ]
    if settings.preserve_external:
        # N0 keeps real pages below the host, away from the virtual primary
        # page that reserves index.html even with --index=0. We lift this
        # common host directory after crawling, preserving relative links.
        # Last match wins. No extension-wide allow rules for outside hosts.
        command += ["--structure=0", "-*", f"+{urlsplit(settings.url).netloc}/*"]
    else:
        # HTML navigation stays on the seed host; external assets may be local.
        # Host directories prevent assets with matching paths overwriting each other.
        command += ["--structure=0", "--near"]
    if settings.block_trackers:
        command.extend(TRACKER_RULES)
    return command


def content_files(folder: Path, engine_running: bool = False):
    has_state = engine_running or (folder / "hts-cache" / "doit.log").is_file()
    for directory, dirs, files in os.walk(folder):
        at_root = Path(directory) == folder
        dirs[:] = [
            d for d in dirs
            if not (Path(directory) / d).is_symlink()
            and not (at_root and has_state and d == "hts-cache")
        ]
        for name in files:
            path = Path(directory) / name
            if (not path.is_symlink()
                    and not (at_root and has_state and name in ENGINE_FILES)):
                yield path


def publish_content(mirror: Path, destination: Path, preserve_external: bool) -> None:
    if not preserve_external:
        return
    entries = [p for p in mirror.iterdir() if p.is_dir() and p.name != "hts-cache"]
    if len(entries) != 1:
        raise RuntimeError("O motor retornou uma estrutura de site inesperada.")
    source = entries[0]
    source_root = mirror.resolve()
    target_root = destination.resolve()
    for entry in source.iterdir():
        target = destination / entry.name
        if (entry.is_symlink() or not entry.resolve().is_relative_to(source_root)
                or target.resolve().parent != target_root):
            raise RuntimeError("O caminho de um arquivo do site é inválido.")
        if target.exists():
            raise RuntimeError(f"Já existe um arquivo no destino: {entry.name}")
    for entry in source.iterdir():
        shutil.move(str(entry), str(destination / entry.name))
    source.rmdir()


def finish_output(folder: Path, preserve_external: bool, runtime: Path, before_report=None) -> None:
    # Move only engine-generated root files aside so genuine website files
    # with the same names can be published without losing them.
    moved = []
    try:
        for name in ENGINE_FILES:
            source = folder / name
            if source.is_file() and not source.is_symlink():
                target = runtime / name
                shutil.move(str(source), str(target))
                moved.append((target, source))
        publish_content(folder, folder, preserve_external)
    except Exception:
        for backup, original in moved:
            if not original.exists():
                shutil.move(str(backup), str(original))
        raise
    if before_report is not None:
        before_report()
    fix_output_charsets(content_files(folder))
    # Audit the final paths before deleting the successful engine state.
    write_report(folder, content_files(folder))
    # Delete the cache only after the engine succeeded and publication finished.
    cache = folder / "hts-cache"
    if cache.exists():
        if cache.is_symlink() or cache.resolve().parent != folder.resolve():
            raise RuntimeError("O caminho do cache é inválido.")
        shutil.rmtree(cache)


def inventory(folder: Path, engine_running: bool = False) -> dict[str, int]:
    files = pages = size = 0
    for path in content_files(folder, engine_running):
        try:
            size += path.stat().st_size
        except OSError:
            continue
        files += 1
        pages += path.suffix.lower() in {".html", ".htm", ".xhtml"}
    return {"files": files, "pages": pages, "bytes": size}


def export_zip(folder: Path, target: Path) -> None:
    folder, target = folder.resolve(), target.resolve()
    if target.is_relative_to(folder):
        raise ValueError("Salve o ZIP fora da pasta do site.")
    # A unique sibling keeps an interrupted export from damaging an existing ZIP.
    with tempfile.NamedTemporaryFile(prefix=target.name + ".", suffix=".part",
                                     dir=target.parent, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with zipfile.ZipFile(staging, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in content_files(folder):
                archive.write(path, path.relative_to(folder).as_posix())
        staging.replace(target)
    except Exception:
        staging.unlink(missing_ok=True)
        raise


class DownloadJob:
    def __init__(self, settings: DownloadSettings, executable: Path | None = None):
        self.settings = settings.validated()
        self.executable = executable
        self.events: queue.Queue = queue.Queue()
        self.cancelled = threading.Event()
        self.force_stop = threading.Event()
        self.process: subprocess.Popen | None = None
        self.has_output = False
        self.cache_created = False
        self.backend = "traditional"
        self.preview_server = None
        self.framework_partial = None
        self.framework_fallback_reason = ""
        self.partial_preserved = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def cancel(self):
        self.cancelled.set()

    def terminate(self):
        self.cancelled.set()
        self.force_stop.set()

    def emit(self, kind, data):
        self.events.put((kind, data))

    def _preserve_framework_partial(self):
        if self.framework_partial is not None and not self.partial_preserved:
            self.framework_partial.preserve_partial(self.settings.folder)
            target = self.settings.folder / "SITECLONER-framework-fallback.txt"
            if target.exists():
                target = target.with_name(target.stem + "-" + str(time.time_ns()) + target.suffix)
            target.write_text("O sistema especializado falhou e foi usado o clonador tradicional.\n"
                              + self.framework_fallback_reason + "\n"
                              + "Recursos estáticos já capturados foram preservados. Nenhuma resposta de API foi salva.\n", encoding="utf-8")
            self.partial_preserved = True

    def _run(self):
        # The default path is the original worker, with no detector/probe/browser.
        if not self.settings.detect_frameworks:
            return self._run_traditional()
        try:
            from framework_detector import select_backend
            self.emit("status", "Verificando bundles de frameworks na página inicial…")
            entry = select_backend(self.settings)
        except Exception:
            entry = None
            self.emit("status", "A detecção não pôde ser concluída. Usando o clonador tradicional…")
        if self.cancelled.is_set():
            self.emit("cancelled", {})
            return
        if entry is None:
            return self._run_traditional()
        runner = None
        try:
            prepare_destination(self.settings)
            from framework_cloner import FrameworkCloner, CaptureCancelled
            runner = FrameworkCloner(self.settings, entry, self.emit, self.cancelled)
            self.backend = "framework"
            result = runner.run()
            self.preview_server = result.server
            self.has_output = True
            stats = inventory(self.settings.folder)
            stats.update(framework=True, validated_pages=result.validated_pages,
                         validated_actions=result.validated_actions, limitations=result.limitations,
                         complete=result.complete, preview_url=result.server.url,
                         seconds=int(time.monotonic() - runner.started))
            self.emit("finished", stats)
            runner.close()
            return
        except Exception as exc:
            if self.cancelled.is_set():
                if runner is not None:
                    runner.preserve_partial(self.settings.folder)
                    runner.close()
                self.has_output = any(content_files(self.settings.folder)) if self.settings.folder.exists() else False
                self.emit("cancelled", inventory(self.settings.folder) if self.settings.folder.exists() else {})
                return
            self.backend = "traditional"
            self.framework_partial = runner
            self.framework_fallback_reason = str(exc)[:1800]
            self.emit("status", "A rotina especializada não pôde validar a cópia. Usando o clonador tradicional…")
        self._run_traditional()

    def _run_traditional(self):
        started = time.monotonic()
        try:
            executable = self.executable or ensure_engine(lambda text: self.emit("status", text))
            if self.cancelled.is_set():
                self.emit("cancelled", {})
                return
            prepare_destination(self.settings)
            folder = self.settings.folder
            # Keep the engine cache in the selected folder while downloading.
            # A stopped/failed job leaves it intact for a subsequent attempt.
            with tempfile.TemporaryDirectory(prefix="sitecloner-") as tmp:
                runtime = Path(tmp)
                output = runtime / "output.log"
                authenticated = bool(self.settings.cookies_text.strip())
                # Session input, native cookie output and HTTP cache live only
                # inside this temporary runtime, never in the clone directory.
                state_folder = runtime if authenticated else folder
                if authenticated:
                    self.settings.cookie_session.write_engine(runtime / "cookies.txt")
                command = build_command(executable, self.settings, logs=runtime if authenticated else None)
                if self.framework_partial is not None:
                    command.extend('-*/' + segment + ending for segment in ('api', 'apis', 'graphql', 'rpc', 'rest') for ending in ('/*', '?*', ''))
                    # The legacy engine may scan JS strings. Do not let fallback
                    # turn known API URLs into static files, regardless of MIME.
                    for api in sorted(self.framework_partial.api_urls):
                        parsed_api = urlsplit(api)
                        literal_path = parsed_api.path.replace('*', '%2A').replace('?', '%3F').replace('[', '%5B').replace(']', '%5D')
                        command.append('-' + parsed_api.netloc + (literal_path + '*' if literal_path not in {'', '/'} else '/?*'))
                with output.open("wb") as stdout:
                    self.process = subprocess.Popen(
                        command, cwd=state_folder, stdout=stdout,
                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                        shell=False,
                    )
                    self.emit("status", "Baixando páginas e arquivos do site…")
                    stop_written = False
                    stop_at = None
                    while self.process.poll() is None:
                        if (self.cancelled.is_set() and not stop_written
                                and (state_folder / "hts-in_progress.lock").is_file()):
                            (state_folder / "hts-abort.lock").touch()
                            stop_written = True
                            stop_at = time.monotonic()
                            self.emit("status", "Interrompendo e preservando os arquivos baixados…")
                        if self.force_stop.is_set() or (
                            stop_at is not None and time.monotonic() - stop_at > 35
                        ):
                            self.process.terminate()
                            self.process.wait(timeout=10)
                            break
                        stats = inventory(folder, engine_running=True)
                        stats["seconds"] = int(time.monotonic() - started)
                        self.emit("progress", stats)
                        time.sleep(0.6)
                    code = self.process.wait()
                self.cache_created = (folder / "hts-cache").exists()
                stats = inventory(folder, engine_running=True)
                self.has_output = stats["files"] > 0
                if self.framework_partial is not None and (self.cancelled.is_set() or code != 0):
                    self._preserve_framework_partial()
                    stats = inventory(folder, engine_running=True)
                    self.has_output = stats["files"] > 0
                if not self.cancelled.is_set() and code == 0 and self.has_output:
                    self.emit("status", "Finalizando os arquivos do site…")
                    if self.framework_partial is None:
                        finish_output(folder, self.settings.preserve_external, runtime)
                    else:
                        finish_output(folder, self.settings.preserve_external, runtime, self._preserve_framework_partial)
                    stats = inventory(folder)
                    if self.framework_partial is not None:
                        stats["framework_fallback"] = True
                    stats["seconds"] = int(time.monotonic() - started)
                    self.emit("finished", stats)
                elif self.cancelled.is_set():
                    stats["seconds"] = int(time.monotonic() - started)
                    self.emit("cancelled", stats)
                else:
                    details = output.read_text(encoding="utf-8", errors="replace")[-2400:]
                    self.emit("error", "O site não pôde ser baixado. Verifique o endereço.\n\n" + details)
        except Exception as exc:
            if self.framework_partial is not None and self.settings.folder.exists():
                self._preserve_framework_partial()
                self.has_output = any(content_files(self.settings.folder))
            self.emit("error", str(exc))
        finally:
            if self.framework_partial is not None:
                try:
                    self._preserve_framework_partial()
                    self.has_output = any(content_files(self.settings.folder))
                finally:
                    self.framework_partial.close()
                    self.framework_partial = None
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
                self.process.wait()
