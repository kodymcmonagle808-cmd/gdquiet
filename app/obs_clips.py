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
COMPLETE_DELAY_S = 3.0     # a completion: a bit longer, so the clip shows the end
# Clips are cut to the attempt: from this long before it started to when the clip was saved.
LEAD_S = 2.0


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


def media_duration(path: str | Path) -> float | None:
    """A finished video file's length in seconds (None if it doesn't say)."""
    import av  # pyright: ignore[reportMissingImports]  (PyAV, FFmpeg: only loaded when a clip is cut)

    with av.open(str(path)) as inp:
        if inp.duration:
            return inp.duration / 1_000_000
        video = next(iter(inp.streams.video), None)
        if video is not None and video.duration and video.time_base:
            return float(video.duration * video.time_base)
    return None


OBS_EXES = {"obs64.exe", "obs32.exe", "obs.exe"}


def obs_running() -> bool:
    """Is OBS open on this PC? (GD Quiet only ever talks to OBS on 127.0.0.1.)"""
    if os.environ.get("GDQUIET_ASSUME_OBS_RUNNING"):
        return True   # the tests talk to a fake OBS
    try:
        import psutil

        return any((p.info.get("name") or "").lower() in OBS_EXES for p in psutil.process_iter(["name"]))
    except Exception:
        return True   # can't tell: try as before


class CutCancelled(RuntimeError):
    """GD Quiet is closing: a cut in progress stops (its half-written file is removed)."""


def cut_video(
    src: str | Path, dst: str | Path, start_s: float, end_s: float | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """Copy `src` from `start_s` to `end_s` (None = the end) into `dst`, without
    re-encoding. Video can only start on a keyframe, so the cut starts at the
    last keyframe at or before `start_s` (OBS puts one every couple of seconds):
    the clip never misses the start. Setting `cancel` stops it (CutCancelled)."""
    import av  # pyright: ignore[reportMissingImports]

    start_s = max(0.0, float(start_s))
    with av.open(str(src)) as inp:
        streams = [st for st in inp.streams if st.type in ("video", "audio")]
        if not streams:
            raise ValueError("no video or audio in the clip")
        video = next((st for st in streams if st.type == "video"), None)
        with av.open(str(dst), "w") as out:
            out_streams = {st.index: out.add_stream_from_template(st) for st in streams}
            # Seek a little early (some files land on the keyframe after the
            # point asked for), then find the right keyframe while reading.
            seek_to = start_s - 10.0
            if seek_to > 0:
                if video is not None and video.time_base:
                    inp.seek(int(seek_to / video.time_base), stream=video, backward=True, any_frame=False)
                else:
                    inp.seek(int(seek_to * 1_000_000), backward=True, any_frame=False)
            origin: float | None = None
            held: list[Any] = []       # packets from the latest keyframe at or before start_s
            finished: set[int] = set()

            def write(pkt: Any) -> None:
                tb = pkt.time_base
                if float(pkt.pts * tb) < (origin or 0.0) - 0.001:
                    return   # audio from just before the first frame
                shift = int(round((origin or 0.0) / tb))
                pkt.pts -= shift
                pkt.dts -= shift
                pkt.stream = out_streams[pkt.stream.index]
                out.mux(pkt)

            for pkt in inp.demux(streams):
                if cancel is not None and cancel.is_set():
                    raise CutCancelled("GD Quiet closed before the clip was cut")
                if pkt.pts is None or pkt.dts is None or pkt.time_base is None:
                    continue   # the empty packets that end each stream
                tb = pkt.time_base
                t = float(pkt.pts * tb)
                if origin is None:
                    is_video = video is None or pkt.stream.type == "video"
                    keyframe = is_video and (video is None or pkt.is_keyframe)
                    if keyframe and t <= start_s + 0.001:
                        held = [pkt]                 # a later keyframe that's still in time
                        continue
                    if not (is_video and t > start_s + 0.001):
                        if held:
                            held.append(pkt)
                        continue
                    # The first frame past start_s: start from the keyframe held, or
                    # (no keyframe before start_s) from this one if it is one.
                    if held:
                        origin = float(min(held[0].pts, held[0].dts) * held[0].time_base)
                        for h in held:
                            write(h)
                        held = []
                    elif keyframe:
                        origin = float(min(pkt.pts, pkt.dts) * tb)
                    else:
                        continue
                if end_s is not None and float(pkt.dts * tb) > end_s:
                    finished.add(pkt.stream.index)
                    if len(finished) == len(streams):
                        break
                    continue
                write(pkt)
            if origin is None and held:      # the file ends before a frame past start_s
                origin = float(min(held[0].pts, held[0].dts) * held[0].time_base)
                for h in held:
                    write(h)
            if origin is None:
                raise ValueError("nothing to keep in that part of the clip")


def _retry(action: Callable[[], Any], tries: int = 40) -> Any:
    """Run `action`, retrying while OBS still has the file open."""
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.25)
    return None


def cut_attempt(path: str | Path, keep_s: float, drop_end_s: float = 0.0) -> tuple[str, str]:
    """Cut the `keep_s` seconds before a saved replay's last `drop_end_s` seconds
    (a clip saved late has that much extra at the end) into a NEW file next to it.

    The replay itself is never changed: Pointercrate and AREDL only accept the
    untouched file from OBS as raw footage ("without any modifications. This
    includes ... trimming"), so it has to survive.

    Returns (result, clip path): "cut" with the new file, or "same" (already
    about that long: nothing to cut) / "short" (the replay doesn't reach back
    `keep_s` seconds) with "" (no new file).
    """
    path = Path(path)
    duration = media_duration(path)
    if not duration:
        return "same", ""
    drop = drop_end_s if drop_end_s > 0.5 else 0.0
    end = duration - drop if drop else None
    start = duration - drop - keep_s
    short = start < -1.0
    start = max(0.0, start)
    if start <= 1.0 and end is None:
        return ("short" if short else "same"), ""
    target = path.with_name(f"{path.stem} (attempt){path.suffix}")
    n = 2
    while target.exists():
        target = path.with_name(f"{path.stem} (attempt {n}){path.suffix}")
        n += 1
    try:
        cut_video(path, target, start, end)
    except BaseException:
        if target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        raise
    return ("short" if short else "cut"), str(target)


class ObsError(RuntimeError):
    """Something a player can act on: OBS closed, wrong password, no Replay Buffer."""


def auth_response(password: str, salt: str, challenge: str) -> str:
    """obs-websocket 5 login: base64(sha256(base64(sha256(password + salt)) + challenge))."""
    secret = base64.b64encode(hashlib.sha256((password + salt).encode("utf-8")).digest()).decode("ascii")
    return base64.b64encode(hashlib.sha256((secret + challenge).encode("utf-8")).digest()).decode("ascii")


def encode_frame(text: str | bytes, opcode: int = 0x1) -> bytes:
    """A masked client frame (clients must mask everything they send)."""
    payload = text if isinstance(text, bytes) else text.encode("utf-8")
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
            if opcode == 0x9:   # ping: the pong carries back exactly the same bytes
                self._send_raw(encode_frame(payload, opcode=0xA))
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
    """Saves clips in the background and remembers how the last try went (for Settings).

    Each clip is cut to the attempt it's for: from just before the attempt
    started to just after the new best or completion.

    - Normally clips come from OBS's Replay Buffer (the last few minutes OBS
      keeps in memory), cut down to the attempt into a copy: the replay itself
      is never changed (raw footage for Pointercrate and AREDL).
    - With "Clip attempts from your recording" on (beta), every clip, short
      or long, comes from OBS's normal recording instead (a 6-hour level won't
      fit in the Replay Buffer): GD Quiet starts recording when you enter a
      level (unless you already are) and stops when you leave; then it cuts
      each winning attempt out of the recording. A recording GD Quiet started is
      kept if a new best or completion is in it (raw footage) and deleted
      otherwise. The Replay Buffer is only used if OBS isn't recording.
    """

    MAX_QUEUED = 3

    def __init__(
        self,
        get_settings: Callable[[], tuple[int, str]],
        log: Callable[..., Any] | None = None,
        get_options: Callable[[], dict[str, Any]] | None = None,
        marker_path: Path | None = None,
    ) -> None:
        """`get_settings()` returns (port, password); `get_options()` returns
        {"trim": bool, "long_record": bool}. `marker_path` remembers, across a crash,
        that GD Quiet's own recording is running (see recover_after_crash)."""
        self._marker_path = marker_path
        self._get_settings = get_settings
        self._get_options = get_options or (lambda: {})
        self._log = log
        self._lock = threading.Lock()
        self._busy = False
        self._queue: list[dict[str, Any]] = []
        # Winning attempts waiting to be cut out of the recording (positions in it, seconds).
        self._pending: list[dict[str, Any]] = []
        self._own_recording = False    # GD Quiet started the recording (so it deletes it after)
        self._own_started_at = 0.0     # when it did (time.monotonic()): to tell if it's still that one
        self._to_delete: list[str] = []  # GD Quiet's own recordings it couldn't delete yet (retried)
        # A new best or completion happened during GD Quiet's own recording: it's
        # kept (raw footage for list submissions), even if no clip was asked for.
        self._keep_recording = False
        self._cancel = threading.Event()  # set as GD Quiet closes: a cut still running stops
        self._obs_closed_noted = False   # "OBS isn't open" noted for the current stretch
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

    def _option(self, name: str, default: bool = True) -> bool:
        try:
            return bool((self._get_options() or {}).get(name, default))
        except Exception:
            return default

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
                if self._option("long_record", False):
                    replay_on = bool(obs.request("GetReplayBufferStatus").get("outputActive"))
                    self._check(replay=replay_on or None)
                    self._set(True, f"Connected to OBS {version}. Clips come from your recording: GD Quiet starts "
                                    "it when you enter a level" + ("." if replay_on else
                                    ". The Replay Buffer is off, which is fine (it's only a backup)."))
                    return dict(self.status)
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

    # ---- the queue (one background thread; jobs run in order) ----

    def _enqueue(self, job: dict[str, Any], limit: bool = False) -> bool:
        with self._lock:
            if limit and sum(1 for j in self._queue if j["kind"] == "clip") >= self.MAX_QUEUED:
                return False
            self._queue.append(job)
            if self._busy:
                return True
            self._busy = True
        threading.Thread(target=self._drain, daemon=True, name="GDQuiet-OBS-Clip").start()
        return True

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._busy = False
                    return
                job = self._queue.pop(0)
            time.sleep(max(0.0, job.get("due", 0.0) - time.monotonic()))
            try:
                {"clip": self._save_one, "enter": self._enter_level, "leave": self._leave_level}[job["kind"]](job)
            except Exception as exc:   # never let a clip break anything else
                self._set(False, f"Clip trouble: {exc}")
            self._sync_marker()

    def save_clip(
        self, reason: str, delay_s: float = CLIP_DELAY_S, rename_to: str | None = None, folder: str | None = None,
        run_started_at: float | None = None,
    ) -> bool:
        """Save a clip in the background. Clips asked for while one is still being
        saved wait their turn (up to MAX_QUEUED); False if the queue is full.

        With `rename_to`, the saved file gets that name (its date and time are
        added, and the extension kept); with `folder`, it goes into that
        sub-folder of OBS's recording folder. `run_started_at` (time.monotonic())
        is when the attempt started: the clip is cut to start just before it.
        """
        # The delay counts from now, not from when the clip before it finishes.
        return self._enqueue({
            "kind": "clip", "due": time.monotonic() + max(0.0, delay_s), "reason": reason,
            "rename_to": rename_to, "folder": folder, "started_at": run_started_at,
        }, limit=True)

    def note_run_worth_keeping(self) -> None:
        """A new best or a completion just happened: GD Quiet's own recording of it is
        never deleted (lists need the untouched recording as raw footage)."""
        self._keep_recording = True

    def note_skipped(self, reason: str) -> None:
        """A clip couldn't be queued (MAX_QUEUED still saving): say so instead of dropping it silently."""
        self._set(False, f"Skipped the {reason} clip: {self.MAX_QUEUED} clips were still being saved.")

    def level_entered(self) -> None:
        """You went into a level: with clipping from the recording on, make sure OBS is recording."""
        if self._option("long_record"):
            self._enqueue({"kind": "enter"})

    @property
    def recording_open(self) -> bool:
        """GD Quiet's own recording is running, or clips are waiting to be cut from a recording."""
        return bool(self._pending or self._own_recording)

    def level_left(self) -> None:
        """You left the level: cut waiting clips out of the recording, stop it if GD Quiet started it."""
        if self._pending or self._own_recording or self._busy or self._to_delete:   # a clip being saved may still add one
            self._enqueue({"kind": "leave"})

    def shutdown(self, timeout: float = 8.0) -> None:
        """GD Quiet is closing: finish waiting clips and stop GD Quiet's own recording."""
        if not (self._pending or self._own_recording or self._busy or self._to_delete):
            return
        done = threading.Event()
        self._enqueue({"kind": "leave", "done": done})
        if not done.wait(timeout):
            # Still cutting (a long attempt): stop the cut instead of exiting under it,
            # which left a half-written clip that won't play. The recording is kept.
            self._cancel.set()
            done.wait(3.0)
        if not self._own_recording:
            return
        # Still busy (cutting a long clip), or OBS didn't answer the stop: stop GD
        # Quiet's recording now, so OBS doesn't keep recording after GD Quiet closes.
        try:
            with self._open() as obs:
                rec = obs.request("GetRecordStatus")
                if rec.get("outputActive") and self._still_ours(rec):
                    obs.request("StopRecord")
            self._own_recording = False
            self._note("stopped GD Quiet's recording as GD Quiet closed")
        except ObsError:
            pass
        self._sync_marker()

    # ---- jobs ----

    def _note(self, message: str) -> None:
        """Log a step (for diagnostics) without changing the status shown in the app."""
        if self._log is not None:
            try:
                self._log("OBS clips: %s", message)
            except Exception:
                pass

    STOP_WAIT_S = 20.0
    # GD Quiet's recording has been running about as long as it's been since GD
    # Quiet started it. One this much shorter isn't it: you stopped GD Quiet's (or
    # paused it) and started your own, which GD Quiet mustn't stop or delete.
    OWN_SLACK_S = 5.0

    def _started_own(self) -> None:
        self._keep_recording = False   # a new recording: only what happens in it counts
        self._own_recording = True
        self._own_started_at = time.monotonic()
        self._sync_marker()

    # ---- after a crash ----

    # A marker older than this is from long ago: whatever OBS records now isn't it.
    MARKER_MAX_AGE_S = 2 * 24 * 3600

    def _sync_marker(self) -> None:
        """Keep the marker file in step: there while GD Quiet's own recording runs.
        If GD Quiet crashes (or is ended in Task Manager, or Windows restarts) mid-level,
        it's still there on the next start, and that recording can be stopped then
        instead of running until OBS is closed (GBs an hour)."""
        if self._marker_path is None:
            return
        try:
            if self._own_recording:
                if not self._marker_path.exists():
                    # Wall-clock time: it has to mean something after a restart of GD Quiet.
                    started = time.time() - (time.monotonic() - self._own_started_at if self._own_started_at else 0.0)
                    self._marker_path.write_text(json.dumps({"started": started}), encoding="utf-8")
            else:
                self._marker_path.unlink(missing_ok=True)
        except OSError:
            pass

    def recover_after_crash(self) -> str:
        """GD Quiet didn't close normally while its own recording ran: stop that recording.

        Only if OBS is recording one that has run since about when GD Quiet started its
        own (one you started later is shorter, and is left alone). The file is kept:
        GD Quiet didn't get to cut the clips out of it. Returns what happened:
        "none", "stopped", "not ours" or "later" (OBS didn't answer: try at the next start).
        """
        if self._marker_path is None or not self._marker_path.exists():
            return "none"
        try:
            started = float(json.loads(self._marker_path.read_text(encoding="utf-8")).get("started") or 0)
        except (OSError, ValueError, AttributeError):
            started = 0.0
        age = time.time() - started
        if not started or not 0 <= age <= self.MARKER_MAX_AGE_S:
            self._marker_path.unlink(missing_ok=True)
            return "none"
        try:
            with self._open() as obs:
                rec = obs.request("GetRecordStatus")
                running_s = float(rec.get("outputDuration") or 0) / 1000.0
                if not rec.get("outputActive") or running_s < age - self.OWN_SLACK_S:
                    result = "not ours"
                else:
                    path = str(obs.request("StopRecord").get("outputPath") or "")
                    result = "stopped"
                    self._set(None, "Stopped the OBS recording GD Quiet started before it closed unexpectedly"
                                    + (f" (kept: {Path(path).name})." if path else "."))
        except ObsError as exc:
            self._note(f"couldn't check for GD Quiet's recording left running after a crash: {exc}")
            return "later"
        self._marker_path.unlink(missing_ok=True)
        return result

    def _still_ours(self, rec: dict[str, Any]) -> bool:
        """Whether the recording OBS reports (GetRecordStatus) is still the one GD Quiet started."""
        if not self._own_started_at:
            return True   # not known: as before
        running_s = float(rec.get("outputDuration") or 0) / 1000.0
        return running_s >= time.monotonic() - self._own_started_at - self.OWN_SLACK_S

    def _wait_until_stopped(self, obs: ObsSocket) -> bool:
        """OBS answers StopRecord before it has finished the file. Wait until it has:
        until then the file can't be cut or deleted, and a new recording can't start."""
        end = time.monotonic() + self.STOP_WAIT_S
        while time.monotonic() < end:
            try:
                if not obs.request("GetRecordStatus").get("outputActive"):
                    return True
            except ObsError:
                return False
            time.sleep(0.25)
        return False

    def _enter_level(self, _job: dict[str, Any]) -> None:
        if not obs_running():
            # OBS isn't open: nothing to record with. Every level entered used to try,
            # fail, log an error and show it in the app (28 times in one player's log).
            if not self._obs_closed_noted:
                self._obs_closed_noted = True
                self._note("OBS isn't open, so attempts aren't recorded for clips until it is")
            return
        self._obs_closed_noted = False
        try:
            with self._open() as obs:
                self._check(connected=True, auth=True)
                if not obs.request("GetRecordStatus").get("outputActive"):
                    obs.request("StartRecord")
                    self._started_own()
                    self._note("started recording for clips (you entered a level)")
        except ObsError as exc:
            self._note_failure(str(exc))
            self._set(False, f"Couldn't start OBS recording for clips. {exc}")

    def _delete_leftovers(self) -> None:
        """Delete GD Quiet's own finished recordings (the clips are already cut from them).
        One OBS still has open stays on the list and is tried again next time."""
        still: list[str] = []
        for path in self._to_delete:
            try:
                _retry(lambda: os.remove(path), tries=8)
                self._note(f"deleted GD Quiet's recording {Path(path).name}")
            except FileNotFoundError:
                pass
            except OSError as exc:
                self._note(f"couldn't delete GD Quiet's recording {Path(path).name} yet: {exc}")
                still.append(path)
        self._to_delete = still

    def _leave_level(self, job: dict[str, Any]) -> None:
        pending, self._pending = self._pending, []
        own, self._own_recording = self._own_recording, False
        keep, self._keep_recording = self._keep_recording, False
        path = ""   # set once OBS has stopped the recording
        try:
            if not pending and not own:
                return
            try:
                with self._open() as obs:
                    rec = obs.request("GetRecordStatus")
                    if not rec.get("outputActive"):
                        if pending:
                            self._set(False, f"Couldn't cut {len(pending)} clip(s): OBS stopped recording before you left the level.")
                        return
                    if own and not self._still_ours(rec):
                        own = False
                        self._note("the recording running isn't the one GD Quiet started (it was stopped or paused in OBS): "
                                   "it's treated as yours, so it's kept")
                        if not pending:
                            return   # nothing to cut: leave your recording alone
                    path = str(obs.request("StopRecord").get("outputPath") or "")
                    stopped = self._wait_until_stopped(obs)
                    self._note(f"stopped recording (you left the level): {Path(path).name if path else 'no file name from OBS'}"
                               + ("" if stopped else ", OBS was still finishing it"))
                    if not own:
                        # Your own recording: carry on in a new file (you're in the menus, so nothing's missed).
                        try:
                            obs.request("StartRecord")
                        except ObsError as exc:
                            self._set(False, f"Couldn't start your OBS recording again after cutting the clip(s): {exc}")
            except ObsError as exc:
                self._note_failure(str(exc))
                if not path:
                    # Nothing was stopped (OBS didn't answer): keep the clips and GD Quiet's
                    # claim on the recording, so leaving the next level, GD Quiet closing or
                    # Geometry Dash closing tries again. Dropping them here left OBS recording
                    # until it was closed, and the file (GBs) never deleted.
                    self._pending = pending + self._pending
                    self._own_recording = self._own_recording or own
                    self._keep_recording = self._keep_recording or keep
                    self._set(False, f"Couldn't stop the recording to cut the clip(s) yet. {exc} "
                                     "GD Quiet tries again when you leave the next level."
                              if pending else f"Couldn't stop GD Quiet's recording yet. {exc}")
                    return
                if pending:
                    self._set(False, f"Couldn't cut {len(pending)} clip(s) from the recording. {exc}")
                return
            if not path:
                if pending:
                    self._set(False, "Couldn't cut the clip(s): OBS didn't say where it saved the recording.")
                return
            for clip in pending:
                self._cut_from_recording(path, clip)
            if own:
                if pending or keep:
                    # A new best or completion is in it: the untouched recording is the
                    # raw footage Pointercrate and AREDL ask for, so it's never deleted.
                    self._note(f"kept GD Quiet's recording (raw footage for list submissions): {Path(path).name}")
                else:
                    self._to_delete.append(path)   # nothing in it worth submitting
        finally:
            self._delete_leftovers()
            done = job.get("done")
            if done is not None:
                done.set()

    def _cut_from_recording(self, recording: str, clip: dict[str, Any]) -> bool:
        src = Path(recording)
        name = clip["rename_to"] or clip["reason"]
        target_dir = src.parent / safe_file_name(clip["folder"], "Clips") if clip["folder"] else src.parent
        stamp = time.strftime("%Y-%m-%d %H-%M", time.localtime(clip["at"]))
        stem = safe_file_name(f"{name} {stamp}")
        target: Path | None = None
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"{stem}{src.suffix}"
            n = 2
            while target.exists():
                target = target_dir / f"{stem} ({n}){src.suffix}"
                n += 1
            _retry(lambda: cut_video(src, target, clip["start"], clip["end"], cancel=self._cancel))
            self._set(True, f"Saved a clip: {target.name}")
            return True
        except Exception as exc:
            try:
                if target is not None and target.exists():
                    target.unlink()
            except OSError:
                pass
            if isinstance(exc, CutCancelled):
                self._set(False, f"The {clip['reason']} clip wasn't cut: GD Quiet closed first. "
                                 f"The recording it's in was kept: {src.name}")
            else:
                self._set(False, f"Couldn't cut the {clip['reason']} clip out of the recording: {exc}")
            return False

    def _save_one(self, job: dict[str, Any]) -> None:
        reason, rename_to, folder = job["reason"], job["rename_to"], job["folder"]
        started_at = job.get("started_at")
        trim = bool(started_at) and self._option("trim")
        # When the clip was meant to be saved: one that waited in the queue (behind
        # another clip or a long cut) must still end there, not when it got its turn.
        due = float(job.get("due") or time.monotonic())
        saved = ""
        try:
            with self._open() as obs:
                self._check(connected=True, auth=True)
                replay_on = bool(obs.request("GetReplayBufferStatus").get("outputActive"))
                need = due - started_at + LEAD_S if started_at else 0.0
                # Clipping from the recording (beta): every attempt, short or long, is
                # cut out of OBS's recording when you leave the level. (The recording
                # has to be cut anyway, so "Cut clips to the attempt" doesn't matter here.)
                from_recording = bool(started_at) and self._option("long_record")
                if from_recording:
                    rec = obs.request("GetRecordStatus")
                    # A paused recording doesn't count the paused time, so where the
                    # attempt is in it can't be worked out: use the Replay Buffer then.
                    if rec.get("outputActive") and not rec.get("outputPaused"):
                        late = max(0.0, time.monotonic() - due)
                        end = max(0.0, float(rec.get("outputDuration") or 0) / 1000.0 - late)
                        self._pending.append({
                            "reason": reason, "rename_to": rename_to, "folder": folder,
                            "start": max(0.0, end - need), "end": end, "at": time.time(),
                        })
                        self._set(True, f"The {reason} clip is cut from your OBS recording when you leave the level.")
                        return
                    if not rec.get("outputActive") and not replay_on:
                        # Recording mode, and OBS wasn't recording: start it for the
                        # next attempt (not the Replay Buffer, which isn't being used).
                        obs.request("StartRecord")
                        self._started_own()
                        self._note("started recording for clips (OBS wasn't recording)")
                        self._set(False, f"Missed the {reason} clip: OBS wasn't recording. It is now, so the next one saves.")
                        return
                if not replay_on:
                    obs.request("StartReplayBuffer")
                    self._check(replay=True)
                    self._set(False, f"Missed the {reason} clip: OBS's Replay Buffer was off. It's on now, so the next one saves.")
                    return
                self._check(replay=True)
                before = self._last_replay(obs) if (rename_to or trim) else ""
                saved_at = time.monotonic()
                obs.request("SaveReplayBuffer")
                if not (rename_to or trim):
                    self._set(True, f"Saved a clip: {reason}.")
                    return
                # OBS writes the file after answering: wait until it reports the new one.
                end_wait = time.monotonic() + 15.0
                while time.monotonic() < end_wait:
                    saved = self._last_replay(obs)
                    if saved and saved != before:
                        break
                    time.sleep(0.3)
            if not saved or saved == before:
                self._set(True, f"Saved a clip: {reason} (OBS didn't say where, so it's not cut or renamed).")
                return
            note = ""
            clip = ""   # the attempt cut into its own file; `saved` (OBS's replay) is never changed
            if trim and started_at:
                late = max(0.0, saved_at - due)
                try:
                    result, clip = _retry(lambda: cut_attempt(saved, need, late))
                    if result == "short":
                        note = (" (the Replay Buffer is shorter than this attempt, so the clip starts partway "
                                "through: raise Maximum Replay Time in OBS, or try Clip attempts from your recording)")
                except Exception as exc:
                    note = f" (couldn't cut it to the attempt: {exc})"
            raw_note = " The untouched replay is kept for list submissions (raw footage)." if clip else ""
            if not rename_to:
                self._set(True, f"Saved a clip: {Path(clip or saved).name}{note}.{raw_note}")
                return
            stamp = time.strftime("%Y-%m-%d %H-%M")
            try:
                if clip:
                    final = rename_clip(clip, f"{rename_to} {stamp}", folder)
                    rename_clip(saved, f"{rename_to} {stamp} (raw)", folder)
                else:
                    final = rename_clip(saved, f"{rename_to} {stamp}", folder)
                self._set(True, f"Saved a clip: {final.name}{note}.{raw_note}")
            except OSError as exc:
                self._set(True, f"Saved a clip: {reason}, but couldn't rename it ({exc}).{note}{raw_note}")
        except ObsError as exc:
            self._note_failure(str(exc))
            self._set(False, f"Couldn't save the {reason} clip. {exc}")
