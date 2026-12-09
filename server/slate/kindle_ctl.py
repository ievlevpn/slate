"""Cross-platform Kindle Scribe controller, auto-discovery, binary sync, and rotating logger.

Replaces OS-specific bash logic so macOS, Windows, and Linux users can discover,
connect, update, view logs, and cleanly stop Slate directly from the browser UI.
"""

from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from typing import Any, Callable

DEFAULT_RELEASE_URL = (
    "https://github.com/ievlevpn/slate/releases/latest/download/slate-kindle-armhf.tar.gz"
)
DEFAULT_RELEASE_API = "https://api.github.com/repos/ievlevpn/slate/releases/latest"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
URL_RE = re.compile(r"https://[^\s\"'<>]+")
MAX_LOG_BYTES = 512 * 1024  # 512 KB per file (keeps 1 backup -> <= 1 MB total)


def _no_window_kwargs() -> dict[str, Any]:
    """Prevent flashing console windows when spawning ssh/tailscale on Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _find_repo_root() -> Path:
    # server/slate/kindle_ctl.py -> repo root is 2 parents up
    here = Path(__file__).resolve()
    return here.parents[2]


def _find_tailscale_bin() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    if sys.platform == "darwin":
        mac_bin = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
        if mac_bin.is_file():
            return str(mac_bin)
    elif sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
            if base:
                cand = Path(base) / "Tailscale" / "tailscale.exe"
                if cand.is_file():
                    return str(cand)
    return None


def _find_ssh_bin() -> str | None:
    found = shutil.which("ssh")
    if found:
        return found
    if sys.platform == "win32":
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        cand = Path(sys_root) / "System32" / "OpenSSH" / "ssh.exe"
        if cand.is_file():
            return str(cand)
    return None


def _detect_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _tcp_probe(host: str, port: int = 22, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class SlateLogger:
    """Thread-safe rotating log file (~/.slate/slate.log) + in-memory ring buffer."""

    def __init__(
        self,
        log_path: Path | None = None,
        *,
        echo_stdout: bool = True,
        max_lines: int = 400,
        on_line: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.log_path = log_path
        self.echo_stdout = echo_stdout
        self.on_line = on_line
        self._lock = threading.Lock()
        self._ring: deque[dict[str, Any]] = deque(maxlen=max_lines)
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.log_path = None

    def log(self, message: str, *, level: str = "info", source: str = "slate") -> dict[str, Any]:
        ts = time.strftime("%H:%M:%S")
        entry = {"ts": ts, "level": level, "source": source, "msg": message}
        formatted = f"[{ts}] [{source}] {message}"
        with self._lock:
            self._ring.append(entry)
            if self.echo_stdout:
                try:
                    print(formatted, flush=True)
                except OSError:
                    pass
            if self.log_path is not None:
                try:
                    if self.log_path.exists() and self.log_path.stat().st_size >= MAX_LOG_BYTES:
                        backup = self.log_path.with_suffix(".log.1")
                        try:
                            backup.unlink(missing_ok=True)
                            self.log_path.rename(backup)
                        except OSError:
                            pass
                    with self.log_path.open("a", encoding="utf-8", errors="replace") as f:
                        f.write(formatted + "\n")
                except OSError:
                    pass
        if self.on_line is not None:
            try:
                self.on_line(entry)
            except Exception:
                pass
        return entry

    def recent(self, limit: int = 250) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._ring)
        return items[-limit:] if limit > 0 else items


class KindleController:
    """Manages Kindle config, discovery, binary sync, SSH streaming process, and updates."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        repo_root: Path | None = None,
        tcp_port: int = 9876,
        logger: SlateLogger | None = None,
        on_state: Callable[[dict[str, Any]], None] | None = None,
        auto_exit: bool = False,
    ) -> None:
        self.data_dir = (data_dir or Path(os.environ.get("SLATE_DATA_DIR") or (Path.home() / ".slate"))).expanduser()
        self.config_path = self.data_dir / "config"
        self.repo_root = repo_root or _find_repo_root()
        self.kindle_dir = self.repo_root / "kindle"
        self.tcp_port = tcp_port
        self.logger = logger or SlateLogger(self.data_dir / "slate.log")
        self.on_state = on_state
        self.auto_exit = auto_exit

        self.host: str = ""
        self.mode: str = "lan"  # lan | usb | tailscale
        self.name: str = "Kindle Scribe"
        self.shadow: bool = False
        self.disconnect_timeout: int = int(os.environ.get("SLATE_TIMEOUT") or "20")
        self.idle_timeout: int = int(os.environ.get("SLATE_IDLE_TIMEOUT") or "1200")

        self.state: str = "idle"  # idle | checking | syncing | auth_required | connecting | connected | error
        self.error: str = ""
        self.auth_url: str = ""
        self.discovered: list[dict[str, str]] = []
        self.update_status: str = ""

        self._ssh_proc: asyncio.subprocess.Process | None = None
        self._connect_task: asyncio.Task[None] | None = None
        self._connecting_guard: bool = False
        self._updating_guard: bool = False
        self._stop_requested: bool = False

        self.load_config()

    def load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            for raw_line in self.config_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if k == "SLATE_KINDLE":
                    self.host = v
                elif k == "SLATE_MODE" and v in ("lan", "usb", "tailscale"):
                    self.mode = v
                elif k == "SLATE_NAME" and v:
                    self.name = v
                elif k == "SLATE_SHADOW":
                    self.shadow = v.lower() in ("1", "true", "yes")
        except OSError:
            pass

    def save_config(
        self,
        *,
        host: str | None = None,
        mode: str | None = None,
        name: str | None = None,
        shadow: bool | None = None,
    ) -> dict[str, Any]:
        if host is not None:
            h = host.strip()
            if h and "@" not in h:
                h = f"root@{h}"
            self.host = h
        if mode in ("lan", "usb", "tailscale"):
            self.mode = mode
        if name is not None and name.strip():
            self.name = name.strip()[:64]
        if shadow is not None:
            self.shadow = bool(shadow)
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            lines = [
                f"SLATE_KINDLE={self.host}",
                f"SLATE_MODE={self.mode}",
                f"SLATE_NAME={self.name}",
            ]
            if self.shadow:
                lines.append("SLATE_SHADOW=1")
            self.config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.logger.log(f"Saved Kindle config: {self.host or '(unset)'} ({self.mode})")
        except OSError as exc:
            self.logger.log(f"Failed saving config: {exc}", level="error")
        self._emit_state()
        return self.status()

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "host": self.host,
            "mode": self.mode,
            "name": self.name,
            "shadow": self.shadow,
            "configured": bool(self.host),
            "authUrl": self.auth_url,
            "error": self.error,
            "discovered": list(self.discovered),
            "updateStatus": self.update_status,
            "logPath": str(self.logger.log_path or ""),
            "pid": os.getpid(),
            "autoExit": self.auto_exit,
            "sshAvailable": _find_ssh_bin() is not None,
        }

    def _emit_state(self) -> None:
        if self.on_state is not None:
            try:
                self.on_state(self.status())
            except Exception:
                pass

    def _set_state(self, state: str, *, error: str = "", auth_url: str | None = None) -> None:
        self.state = state
        self.error = error
        if auth_url is not None:
            self.auth_url = auth_url
        elif state in ("idle", "connected"):
            self.auth_url = ""
        self._emit_state()

    def mark_device_connected(self, connected: bool) -> None:
        if connected:
            if self.state in ("connecting", "checking", "syncing", "auth_required"):
                self._set_state("connected")
        else:
            if self.state == "connected" and (self._ssh_proc is None or self._ssh_proc.returncode is not None):
                self._set_state("idle")

    def is_busy(self) -> bool:
        return self.state in ("checking", "syncing", "auth_required", "connecting", "connected") or (
            self._ssh_proc is not None and self._ssh_proc.returncode is None
        )

    def _discover_sync(self) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        if _tcp_probe("192.168.15.244", 22, timeout=0.45):
            found.append(
                {
                    "host": "root@192.168.15.244",
                    "label": "Kindle Scribe (USB)",
                    "mode": "usb",
                    "source": "usb",
                }
            )

        ts_bin = _find_tailscale_bin()
        if ts_bin:
            try:
                proc = subprocess.run(
                    [ts_bin, "status", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    **_no_window_kwargs(),
                )
                if proc.returncode == 0 and proc.stdout:
                    data = json.loads(proc.stdout)
                    peers = data.get("Peer") or {}
                    for peer in peers.values():
                        if not isinstance(peer, dict) or not peer.get("Online"):
                            continue
                        dns = str(peer.get("DNSName") or "").rstrip(".")
                        hname = str(peer.get("HostName") or "")
                        short = dns.split(".")[0] if dns else hname
                        check = f"{short} {hname}".lower()
                        if "scribe" in check or "kindle" in check:
                            target = short or hname
                            if target:
                                label = (
                                    "Kindle Scribe Colorsoft"
                                    if "colorsoft" in check
                                    else "Kindle Scribe"
                                )
                                found.append(
                                    {
                                        "host": f"root@{target}",
                                        "label": f"{label} ({target})",
                                        "mode": "lan",
                                        "source": "tailscale",
                                    }
                                )
            except Exception:
                pass
        return found

    async def discover(self) -> list[dict[str, str]]:
        loop = asyncio.get_running_loop()
        self.discovered = await loop.run_in_executor(None, self._discover_sync)
        self._emit_state()
        return self.discovered

    def _detect_target_ip_sync(self) -> str:
        if self.mode == "usb":
            return "192.168.15.201"
        if self.mode == "tailscale":
            ts_bin = _find_tailscale_bin()
            if ts_bin:
                try:
                    proc = subprocess.run(
                        [ts_bin, "ip", "-4"],
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                        **_no_window_kwargs(),
                    )
                    if proc.returncode == 0:
                        first = proc.stdout.strip().splitlines()
                        if first:
                            return first[0].strip()
                except Exception:
                    pass
            return ""
        return _detect_lan_ip()

    def _local_binary_hash(self) -> str:
        bin_path = self.kindle_dir / "slate-kindle"
        sh_path = self.kindle_dir / "launch-slate.sh"
        if not bin_path.is_file() or not sh_path.is_file():
            return ""
        h1 = hashlib.sha256(bin_path.read_bytes()).hexdigest()
        h2 = hashlib.sha256(sh_path.read_bytes()).hexdigest()
        # Matches bin/slate's `shasum -a 256 slate-kindle launch-slate.sh | shasum -a 256` conceptually;
        # deterministic across all OSes (re-syncs once when switching from bash to Python controller).
        return hashlib.sha256(f"{h1}:{h2}".encode("ascii")).hexdigest()

    def _download_prebuilt_sync(self) -> tuple[bool, str]:
        url = os.environ.get("SLATE_RELEASE_URL") or DEFAULT_RELEASE_URL
        self.logger.log(f"Downloading prebuilt Kindle binary from {url}")
        req = urllib.request.Request(url, headers={"User-Agent": "Slate-Desktop/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                raw = resp.read()
            self.kindle_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
                for member in tf.getmembers():
                    name = Path(member.name).name
                    if name not in ("slate-kindle", "launch-slate.sh"):
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    dest = self.kindle_dir / name
                    tmp_dest = self.kindle_dir / f".{name}.tmp.{os.getpid()}"
                    tmp_dest.write_bytes(extracted.read())
                    try:
                        os.chmod(tmp_dest, 0o755)
                    except OSError:
                        pass
                    os.replace(tmp_dest, dest)
            if not (self.kindle_dir / "slate-kindle").is_file():
                return False, "Archive did not contain slate-kindle"
            self.logger.log("Downloaded kindle/slate-kindle successfully.")
            return True, "Downloaded latest Kindle binary"
        except Exception as exc:
            self.logger.log(f"Binary download failed: {exc}", level="error")
            return False, str(exc)

    def _make_deploy_tar_bytes(self) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for fname in ("slate-kindle", "launch-slate.sh"):
                p = self.kindle_dir / fname
                info = tarfile.TarInfo(name=fname)
                data = p.read_bytes()
                if fname.endswith(".sh"):
                    # Normalize CRLF -> LF so Windows Git checkouts never break Kindle BusyBox sh
                    data = data.replace(b"\r\n", b"\n")
                info.size = len(data)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def _scan_for_auth_url(self, line: str) -> None:
        if self.state == "connected":
            return
        clean = ANSI_RE.sub("", line)
        m = URL_RE.search(clean)
        if m:
            url = m.group(0).rstrip(".,);")
            if "tailscale.com" in url or "login." in url or "auth" in url:
                self.logger.log(f"SSH authentication required: {url}", level="warn", source="ssh")
                self._set_state("auth_required", auth_url=url)

    async def _run_ssh_capture(
        self,
        args: list[str],
        *,
        stdin_bytes: bytes | None = None,
        timeout: float = 90.0,
    ) -> tuple[int, str, str]:
        ssh_bin = _find_ssh_bin()
        if not ssh_bin:
            return 127, "", "OpenSSH client (ssh) not found on PATH"
        proc = await asyncio.create_subprocess_exec(
            ssh_bin,
            *args,
            stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **_no_window_kwargs(),
        )
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        async def _write_stdin() -> None:
            if stdin_bytes is None or proc.stdin is None:
                return
            try:
                proc.stdin.write(stdin_bytes)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        async def _read_stream(stream: asyncio.StreamReader | None, bucket: list[str], src: str) -> None:
            if stream is None:
                return
            while True:
                line_b = await stream.readline()
                if not line_b:
                    break
                text = line_b.decode("utf-8", errors="replace").rstrip("\r\n")
                bucket.append(text)
                if text:
                    self._scan_for_auth_url(text)
                    if src == "ssh-err":
                        self.logger.log(text, source="ssh")

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    _write_stdin(),
                    _read_stream(proc.stdout, stdout_chunks, "ssh-out"),
                    _read_stream(proc.stderr, stderr_chunks, "ssh-err"),
                    proc.wait(),
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            return 124, "\n".join(stdout_chunks), "SSH timed out"
        except BaseException:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            raise
        return proc.returncode or 0, "\n".join(stdout_chunks), "\n".join(stderr_chunks)

    async def _sync_kindle_if_needed(self) -> bool:
        bin_path = self.kindle_dir / "slate-kindle"
        sh_path = self.kindle_dir / "launch-slate.sh"
        if not bin_path.is_file() or not sh_path.is_file():
            self._set_state("syncing")
            loop = asyncio.get_running_loop()
            ok, msg = await loop.run_in_executor(None, self._download_prebuilt_sync)
            if not ok:
                self._set_state("error", error=f"Could not download Kindle binary: {msg}")
                return False

        want = self._local_binary_hash()
        if not want:
            self._set_state("error", error="Missing kindle/slate-kindle or launch-slate.sh")
            return False
        self._set_state("checking")
        self.logger.log(f"Checking {self.host}...")
        rc, out, err = await self._run_ssh_capture(
            [
                "-o",
                "ConnectTimeout=8",
                "-o",
                "StrictHostKeyChecking=accept-new",
                self.host,
                "cat /mnt/us/slate/.stamp 2>/dev/null || true",
            ],
            timeout=90.0,
        )
        if self._stop_requested:
            return False
        if rc != 0:
            msg = err.strip().splitlines()[-1] if err.strip() else f"SSH failed (exit {rc})"
            self._set_state("error", error=msg)
            return False

        got = out.strip()
        if got != want:
            self._set_state("syncing", auth_url="")
            self.logger.log(f"Syncing updated Slate binary to {self.host}:/mnt/us/slate/...")
            tar_bytes = self._make_deploy_tar_bytes()
            remote_cmd = (
                "mkdir -p /mnt/us/slate && rm -f /mnt/us/slate/._* && "
                f"tar -C /mnt/us/slate -xf - && printf '%s\\n' {shlex.quote(want)} > /mnt/us/slate/.stamp"
            )
            rc2, _, err2 = await self._run_ssh_capture(
                [
                    "-o",
                    "ConnectTimeout=8",
                    "-o",
                    "StrictHostKeyChecking=accept-new",
                    self.host,
                    remote_cmd,
                ],
                stdin_bytes=tar_bytes,
                timeout=90.0,
            )
            if self._stop_requested:
                return False
            if rc2 != 0:
                msg = err2.strip().splitlines()[-1] if err2.strip() else f"Deploy failed (exit {rc2})"
                self._set_state("error", error=msg)
                return False
            self.logger.log(f"Deployed Slate binary to {self.host}.")
        return True

    async def stop_remote(self) -> None:
        if not self.host:
            return
        ssh_bin = _find_ssh_bin()
        if not ssh_bin:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                ssh_bin,
                "-o",
                "ConnectTimeout=5",
                "-o",
                "BatchMode=yes",
                self.host,
                "killall slate-kindle 2>/dev/null || true; "
                "/tmp/slate-kindle --reset-wet-ink 2>/dev/null || true; "
                "lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                **_no_window_kwargs(),
            )
            await asyncio.wait_for(proc.wait(), timeout=6.0)
        except Exception:
            pass

    async def disconnect(self, *, stop_kindle: bool = True) -> dict[str, Any]:
        self._stop_requested = True
        if self._connect_task is not None and not self._connect_task.done():
            self._connect_task.cancel()
            try:
                await self._connect_task
            except (asyncio.CancelledError, Exception):
                pass
        self._connect_task = None

        if self._ssh_proc is not None and self._ssh_proc.returncode is None:
            try:
                self._ssh_proc.terminate()
                await asyncio.wait_for(self._ssh_proc.wait(), timeout=2.0)
            except Exception:
                try:
                    self._ssh_proc.kill()
                except Exception:
                    pass
        self._ssh_proc = None

        if stop_kindle and self.host:
            self.logger.log(f"Stopping Slate on {self.host}...")
            await self.stop_remote()
        self._set_state("idle", error="", auth_url="")
        return self.status()

    async def connect(self) -> dict[str, Any]:
        if self._connecting_guard or (self._connect_task is not None and not self._connect_task.done()):
            return self.status()
        self._connecting_guard = True
        try:
            if not self.host:
                # Try automatic discovery before failing
                found = await self.discover()
                if len(found) == 1:
                    self.save_config(
                        host=found[0]["host"],
                        mode=found[0]["mode"],
                        name="Kindle Scribe Colorsoft" if "colorsoft" in found[0]["host"].lower() else "Kindle Scribe",
                    )
                else:
                    self._set_state("error", error="No Kindle configured — pick or enter your Scribe host below.")
                    return self.status()

            self._stop_requested = False
            self._connect_task = asyncio.create_task(self._connect_flow())
            return self.status()
        finally:
            self._connecting_guard = False

    async def _connect_flow(self) -> None:
        try:
            ssh_bin = _find_ssh_bin()
            if not ssh_bin:
                self._set_state("error", error="OpenSSH (ssh) not found on this computer.")
                return

            loop = asyncio.get_running_loop()
            target_ip = await loop.run_in_executor(None, self._detect_target_ip_sync)
            if not target_ip:
                self._set_state("error", error=f"Could not detect laptop IP for mode '{self.mode}'.")
                return

            if not await self._sync_kindle_if_needed():
                return

            self._set_state("connecting", auth_url="")
            self.logger.log(f"Launching Slate on {self.host} -> {target_ip}:{self.tcp_port} ({self.mode})")

            remote_args = [
                f"{target_ip}:{self.tcp_port}",
                "--name",
                self.name or "Kindle Scribe",
                "--disconnect-timeout",
                str(self.disconnect_timeout),
                "--idle-timeout",
                str(self.idle_timeout),
            ]
            if self.shadow:
                remote_args.append("--shadow")
            quoted_args = " ".join(shlex.quote(a) for a in remote_args)
            remote_cmd = f"killall slate-kindle 2>/dev/null || true; exec sh /mnt/us/slate/launch-slate.sh {quoted_args}"

            self._ssh_proc = await asyncio.create_subprocess_exec(
                ssh_bin,
                "-o",
                "ConnectTimeout=8",
                "-o",
                "ServerAliveInterval=10",
                "-o",
                "StrictHostKeyChecking=accept-new",
                self.host,
                remote_cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **_no_window_kwargs(),
            )

            async def _pump(stream: asyncio.StreamReader | None, src: str) -> None:
                if stream is None:
                    return
                while True:
                    raw = await stream.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line:
                        self._scan_for_auth_url(line)
                        self.logger.log(line, source=src)

            await asyncio.gather(
                _pump(self._ssh_proc.stdout, "kindle"),
                _pump(self._ssh_proc.stderr, "kindle"),
            )
            rc = await self._ssh_proc.wait()
            self._ssh_proc = None
            if not self._stop_requested:
                if rc == 0:
                    self.logger.log("Kindle Slate exited cleanly.")
                    self._set_state("idle")
                else:
                    self.logger.log(f"Kindle SSH session ended (exit {rc}).", level="warn")
                    self._set_state("idle" if self.state == "connected" else "error", error="" if self.state == "connected" else f"SSH exited ({rc})")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.logger.log(f"Connect error: {exc}", level="error")
            self._set_state("error", error=str(exc))

    async def update_slate(self) -> dict[str, Any]:
        """Pull latest repo (if git checkout) + download latest prebuilt Kindle binary."""
        if self._updating_guard:
            return {"ok": True, "message": "Update already in progress", "status": self.status()}
        self._updating_guard = True
        loop = asyncio.get_running_loop()

        def _do_update() -> tuple[bool, str]:
            notes: list[str] = []
            if (self.repo_root / ".git").exists() and shutil.which("git"):
                try:
                    p = subprocess.run(
                        ["git", "-C", str(self.repo_root), "pull", "--ff-only"],
                        capture_output=True,
                        text=True,
                        timeout=20.0,
                        **_no_window_kwargs(),
                    )
                    out = (p.stdout or p.stderr or "").strip()
                    if p.returncode == 0:
                        notes.append("App updated" if "Already up to date" not in out else "App up to date")
                    else:
                        notes.append("Git pull skipped (local edits)")
                except Exception as exc:
                    notes.append(f"Git pull failed: {exc}")
            ok, msg = self._download_prebuilt_sync()
            if ok:
                notes.append("Kindle binary updated (syncs on next connect)")
            else:
                notes.append(f"Kindle binary download failed: {msg}")
            return ok, " · ".join(notes)

        try:
            self.update_status = "Updating..."
            self._emit_state()
            ok, summary = await loop.run_in_executor(None, _do_update)
            self.update_status = summary
            self.logger.log(f"Update: {summary}")
            self._emit_state()
            return {"ok": ok, "message": summary, "status": self.status()}
        finally:
            self._updating_guard = False
