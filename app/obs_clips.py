"""OBS auto-clips: save OBS's Replay Buffer on a new best or a completed level.

OBS 28 and newer has a WebSocket server built in (Tools > WebSocket Server
Settings). GD Quiet connects to it on this PC only (127.0.0.1), logs in with
the password shown there, and asks OBS to save its Replay Buffer: the last
few seconds/minutes OBS keeps in memory become a video file, like pressing
OBS's own "Save Replay" hotkey. Nothing else is sent, and only while the
setting is on (it's off until turned on).

The WebSocket client is a small one written here (the protocol is simple and
GD Quiet has no WebSocket library): one short connection per clip.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any, Callable

OBS_HOST = "127.0.0.1"
CONNECT_TIMEOUT_S = 3.0
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# Wait a moment after a new best (you just died) or a completion before
# saving, so the clip includes it.
CLIP_DELAY_S = 1.5


_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_file_name(text: str, fallback: str = "clip") -> str:
    """`text` made safe as a Windows file or folder name."""
    name = _BAD_NAME_CHARS.sub(" ", str(text or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")[:120]
    if not name or name.lower() in _RESERVED:
        return fallback
    return name


def rename_clip(path: str, new_stem: str, folder: str | None = None, tries: int = 20) -> Path:
    """Rename a saved clip (keeping its extension), optionally into a sub-folder.
    Adds " (2)", " (3)"... if the name is taken. Retries while OBS still has it open."""
    src = Path(path)
    target_dir = src.parent / safe_file_name(folder, "Clips") if folder else src.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_file_name(new_stem)
    target = target_dir / f"{stem}{src.suffix}"
    n = 2
    while target.exists():
        target = target_dir / f"{stem} ({n}){src.suffix}"
        n += 1
    for attempt in range(tries):
        try:
            os.replace(src, target)
            return target
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.25)
    return target


class ObsError(RuntimeError):
    """Something a player can act on: OBS closed, wrong password, no Replay Buffer."""


def auth_response(password: str, salt: str, challenge: str) -> str:
    """obs-websocket 5 login: base64(sha256(base64(sha256(password + salt)) + challenge))."""
    secret = base64.b64encode(hashlib.sha256((password + salt).encode("utf-8")).digest()).decode("ascii")
    return base64.b64encode(hashlib.sha256((secret + challenge).encode("utf-8")).digest()).decode("ascii")


def encode_frame(text: str, opcode: int = 0x1) -> bytes:
    """A masked client frame (clients must mask everything they send)."""
    payload = text.encode("utf-8")
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    mask = os.urandom(4)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


class ObsSocket:
    """A minimal obs-websocket 5 client (JSON over a WebSocket)."""

    def __init__(self, port: int, password: str = "", host: str = OBS_HOST, timeout: float = CONNECT_TIMEOUT_S) -> None:
        self.host, self.port, self.password, self.timeout = host, int(port), password, timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        self._next_id = 0

    # ---- WebSocket ----

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ObsError("OBS closed the connection.")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def _recv_message(self) -> dict[str, Any]:
        parts: list[bytes] = []
        while True:
            b0, b1 = self._recv_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b1 & 0x80 else b""
            payload = self._recv_exact(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:   # close
                code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 0
                if code == 4009:
                    raise ObsError("OBS refused the password. Check it in OBS: Tools > WebSocket Server Settings.")
                reason = payload[2:].decode("utf-8", "replace")
                raise ObsError(f"OBS closed the connection{': ' + reason if reason else ''}.")
            if opcode == 0x9:   # ping
                self._send_raw(encode_frame(payload.decode("utf-8", "replace"), opcode=0xA))
                continue
            if opcode == 0xA:   # pong
                continue
            parts.append(payload)
            if fin:
                try:
                    message = json.loads(b"".join(parts).decode("utf-8"))
                except ValueError as exc:
                    raise ObsError("OBS sent something GD Quiet couldn't read.") from exc
                return message if isinstance(message, dict) else {}

    def _send_raw(self, data: bytes) -> None:
        assert self._sock is not None
        self._sock.sendall(data)

    def _send(self, message: dict[str, Any]) -> None:
        self._send_raw(encode_frame(json.dumps(message)))

    # ---- obs-websocket ----

    def connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise ObsError(
                "Couldn't reach OBS. Open OBS and turn on Tools > WebSocket Server Settings > Enable WebSocket server "
                f"(port {self.port})."
            ) from exc
        self._sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            "GET / HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
            "Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n"
        )
        try:
            self._send_raw(request.encode("ascii"))
            while b"\r\n\r\n" not in self._buf:
                chunk = self._sock.recv(4096)
                if not chunk:
                    raise ObsError("OBS closed the connection.")
                self._buf += chunk
                if len(self._buf) > 16384:
                    raise ObsError("That port isn't OBS's WebSocket server.")
            head, self._buf = self._buf.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            if " 101 " not in f"{lines[0]} ":
                raise ObsError("That port isn't OBS's WebSocket server.")
            expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            accept = next((ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("sec-websocket-accept:")), "")
            if accept != expected:
                raise ObsError("That port isn't OBS's WebSocket server.")

            hello = self._recv_message()
            if hello.get("op") != 0:
                raise ObsError("That port isn't OBS's WebSocket server.")
            identify: dict[str, Any] = {"rpcVersion": 1, "eventSubscriptions": 0}
            auth = (hello.get("d") or {}).get("authentication")
            if isinstance(auth, dict):
                if not self.password:
                    raise ObsError("OBS's WebSocket server needs its password. Copy it from Tools > WebSocket Server Settings > Show Connect Info.")
                identify["authentication"] = auth_response(self.password, str(auth.get("salt", "")), str(auth.get("challenge", "")))
            self._send({"op": 1, "d": identify})
            if self._recv_message().get("op") != 2:
                raise ObsError("OBS didn't accept the connection.")
        except socket.timeout as exc:
            self.close()
            raise ObsError("OBS didn't answer in time.") from exc
        except OSError as exc:
            self.close()
            raise ObsError(f"Lost the connection to OBS: {exc}") from exc
        except ObsError:
            self.close()
            raise

    def request(self, request_type: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request; returns its responseData. Raises ObsError if OBS says no."""
        self._next_id += 1
        request_id = f"gdquiet-{self._next_id}"
        body: dict[str, Any] = {"requestType": request_type, "requestId": request_id}
        if data:
            body["requestData"] = data
        try:
            self._send({"op": 6, "d": body})
            while True:
                message = self._recv_message()
                d = message.get("d") or {}
                if message.get("op") == 7 and d.get("requestId") == request_id:
                    status = d.get("requestStatus") or {}
                    if not status.get("result"):
                        raise ObsError(str(status.get("comment") or f"OBS couldn't do {request_type} (code {status.get('code')})."))
                    return d.get("responseData") or {}
        except socket.timeout as exc:
            raise ObsError("OBS didn't answer in time.") from exc
        except OSError as exc:
            raise ObsError(f"Lost the connection to OBS: {exc}") from exc

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def __enter__(self) -> "ObsSocket":
        if self._sock is None:
            self.connect()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


class ObsClipper:
    """Saves clips in the background and remembers how the last try went (for Settings)."""

    def __init__(self, get_settings: Callable[[], tuple[int, str]], log: Callable[..., Any] | None = None) -> None:
        """`get_settings()` returns (port, password)."""
        self._get_settings = get_settings
        self._log = log
        self._lock = threading.Lock()
        self._busy = False
        self._queue: list[tuple[float, str, str | None, str | None]] = []
        self.status: dict[str, Any] = {"ok": None, "message": "", "at": 0.0}
        # What the last talk with OBS found, for the OBS tab's setup checklist:
        # None = not known yet (no test or clip since GD Quiet started).
        self.checks: dict[str, Any] = {"connected": None, "auth": None, "replay": None, "version": "", "at": 0.0}

    def _check(self, **found: Any) -> None:
        self.checks = {**self.checks, **found, "at": time.time()}

    def _set(self, ok: bool | None, message: str) -> None:
        self.status = {"ok": ok, "message": message, "at": time.time()}
        if self._log is not None:
            try:
                self._log("OBS clips: %s", message)
            except Exception:
                pass

    def _open(self) -> ObsSocket:
        port, password = self._get_settings()
        sock = ObsSocket(port, password)
        sock.connect()
        return sock

    def test(self) -> dict[str, Any]:
        """Connect and check the Replay Buffer (starts it if it's off). Runs on the caller's thread."""
        try:
            with self._open() as obs:
                version = obs.request("GetVersion").get("obsVersion", "")
                self._check(connected=True, auth=True, version=str(version or ""))
                if not obs.request("GetReplayBufferStatus").get("outputActive"):
                    obs.request("StartReplayBuffer")
                    self._set(True, f"Connected to OBS {version}. The Replay Buffer was off, so GD Quiet started it.")
                else:
                    self._set(True, f"Connected to OBS {version}. The Replay Buffer is running: clips are ready.")
                self._check(replay=True)
        except ObsError as exc:
            self._note_failure(str(exc))
            self._set(False, str(exc) if "Replay" not in str(exc) else self._replay_hint(str(exc)))
        return dict(self.status)

    def _note_failure(self, message: str) -> None:
        if "Replay" in message:
            self._check(connected=True, auth=True, replay=False)   # OBS answered; its Replay Buffer is the problem
        elif "password" in message.lower():
            self._check(connected=True, auth=False)                # reached OBS, but the password is wrong or missing
        else:
            self._check(connected=False)

    @staticmethod
    def _replay_hint(message: str) -> str:
        return f"{message} Turn on the Replay Buffer in OBS: Settings > Output > Replay Buffer."

    def _last_replay(self, obs: ObsSocket) -> str:
        try:
            return str(obs.request("GetLastReplayBufferReplay").get("savedReplayPath") or "")
        except ObsError:
            return ""   # none saved yet this OBS session

    MAX_QUEUED = 3

    def save_clip(
        self, reason: str, delay_s: float = CLIP_DELAY_S, rename_to: str | None = None, folder: str | None = None,
    ) -> bool:
        """Save a clip in the background. Clips asked for while one is still being
        saved wait their turn (up to MAX_QUEUED); False if the queue is full.

        With `rename_to`, the saved file gets that name (its date and time are
        added, and the extension kept); with `folder`, it goes into that
        sub-folder of OBS's recording folder.
        """
        with self._lock:
            if len(self._queue) >= self.MAX_QUEUED:
                return False
            # The delay counts from now, not from when the clip before it finishes.
            self._queue.append((time.monotonic() + max(0.0, delay_s), reason, rename_to, folder))
            if self._busy:
                return True
            self._busy = True

        def drain() -> None:
            while True:
                with self._lock:
                    if not self._queue:
                        self._busy = False
                        return
                    due, reason, rename_to, folder = self._queue.pop(0)
                time.sleep(max(0.0, due - time.monotonic()))
                self._save_one(reason, rename_to, folder)

        threading.Thread(target=drain, daemon=True, name="GDQuiet-OBS-Clip").start()
        return True

    def _save_one(self, reason: str, rename_to: str | None, folder: str | None) -> None:
        try:
            with self._open() as obs:
                self._check(connected=True, auth=True)
                if not obs.request("GetReplayBufferStatus").get("outputActive"):
                    obs.request("StartReplayBuffer")
                    self._check(replay=True)
                    self._set(False, f"Missed the {reason} clip: OBS's Replay Buffer was off. It's on now, so the next one saves.")
                    return
                self._check(replay=True)
                before = self._last_replay(obs) if rename_to else ""
                obs.request("SaveReplayBuffer")
                if not rename_to:
                    self._set(True, f"Saved a clip: {reason}.")
                    return
                # OBS writes the file after answering: wait until it reports the new one.
                saved = ""
                end = time.monotonic() + 15.0
                while time.monotonic() < end:
                    saved = self._last_replay(obs)
                    if saved and saved != before:
                        break
                    time.sleep(0.3)
            if not saved or saved == before:
                self._set(True, f"Saved a clip: {reason} (OBS didn't say where, so it keeps OBS's name).")
                return
            stamp = time.strftime("%Y-%m-%d %H-%M")
            try:
                final = rename_clip(saved, f"{rename_to} {stamp}", folder)
                self._set(True, f"Saved a clip: {final.name}")
            except OSError as exc:
                self._set(True, f"Saved a clip: {reason}, but couldn't rename it ({exc}).")
        except ObsError as exc:
            self._note_failure(str(exc))
            self._set(False, f"Couldn't save the {reason} clip. {exc}")
        except Exception as exc:   # never let a clip break anything else
            self._set(False, f"Couldn't save the {reason} clip: {exc}")
