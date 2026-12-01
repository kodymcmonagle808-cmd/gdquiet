"""OBS auto-clips: the small obs-websocket 5 client, against a fake OBS on localhost."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
import _isolation  # noqa: E402,F401  (temp APPDATA, no log file, no game access)

import obs_clips  # noqa: E402

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakeObs:
    """Just enough of OBS's WebSocket server: handshake, Hello/Identify (with a
    password if set), and the replay buffer requests."""

    def __init__(self, password: str = "", replay_on: bool = True) -> None:
        self.password = password
        self.replay_on = replay_on
        self.requests: list[str] = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        self._stop = True
        self.server.close()

    @staticmethod
    def _send(conn: socket.socket, obj: dict | None = None, opcode: int = 1, raw: bytes = b"") -> None:
        payload = json.dumps(obj).encode() if obj is not None else raw
        head = bytes([0x80 | opcode])
        head += bytes([len(payload)]) if len(payload) < 126 else bytes([126]) + struct.pack(">H", len(payload))
        conn.sendall(head + payload)

    @staticmethod
    def _recv(conn: socket.socket) -> dict:
        def exact(n: int) -> bytes:
            data = b""
            while len(data) < n:
                chunk = conn.recv(n - len(data))
                if not chunk:
                    raise ConnectionError
                data += chunk
            return data

        b0, b1 = exact(2)
        assert b1 & 0x80, "clients must mask their frames"
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", exact(2))[0]
        mask = exact(4)
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(exact(n)))
        return json.loads(payload)

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            key = next(ln.split(":", 1)[1].strip() for ln in data.decode().split("\r\n") if ln.lower().startswith("sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            conn.sendall(
                f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode()
            )
            hello: dict = {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1}
            salt, challenge = "c2FsdA==", "Y2hhbGxlbmdl"
            if self.password:
                hello["authentication"] = {"salt": salt, "challenge": challenge}
            self._send(conn, {"op": 0, "d": hello})
            ident = self._recv(conn)
            if self.password and ident["d"].get("authentication") != obs_clips.auth_response(self.password, salt, challenge):
                self._send(conn, opcode=8, raw=struct.pack(">H", 4009) + b"Authentication failed.")
                return
            self._send(conn, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
            while True:
                req = self._recv(conn)["d"]
                kind = req["requestType"]
                self.requests.append(kind)
                data_out: dict = {}
                ok, comment = True, ""
                if kind == "GetVersion":
                    data_out = {"obsVersion": "31.0.0"}
                elif kind == "GetReplayBufferStatus":
                    data_out = {"outputActive": self.replay_on}
                elif kind == "StartReplayBuffer":
                    self.replay_on = True
                elif kind == "SaveReplayBuffer":
                    ok, comment = self.replay_on, "" if self.replay_on else "Replay buffer is not active."
                self._send(conn, {"op": 7, "d": {
                    "requestType": kind, "requestId": req["requestId"],
                    "requestStatus": {"result": ok, "code": 100 if ok else 501, "comment": comment},
                    "responseData": data_out,
                }})
        except (ConnectionError, OSError, StopIteration, json.JSONDecodeError):
            pass
        finally:
            conn.close()


def wait_for(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class ObsClipTests(unittest.TestCase):
    def test_auth_matches_the_obs_websocket_5_formula(self) -> None:
        # Worked example: secret = b64(sha256("supersecretpassword" + salt)), then with the challenge.
        secret = base64.b64encode(hashlib.sha256(b"pwsalt").digest()).decode()
        expected = base64.b64encode(hashlib.sha256((secret + "chal").encode()).digest()).decode()
        self.assertEqual(obs_clips.auth_response("pw", "salt", "chal"), expected)

    def test_frames_are_masked_and_sized(self) -> None:
        frame = obs_clips.encode_frame("x" * 300)
        self.assertEqual(frame[0], 0x81)
        self.assertEqual(frame[1], 0x80 | 126)
        self.assertEqual(struct.unpack(">H", frame[2:4])[0], 300)

    def test_saves_a_clip_with_a_password(self) -> None:
        obs = FakeObs(password="hunter2")
        self.addCleanup(obs.close)
        clipper = obs_clips.ObsClipper(lambda: (obs.port, "hunter2"))
        self.assertTrue(clipper.save_clip("new best", delay_s=0))
        self.assertTrue(wait_for(lambda: "SaveReplayBuffer" in obs.requests))
        self.assertTrue(wait_for(lambda: clipper.status["ok"] is True))
        self.assertIn("Saved a clip", clipper.status["message"])

    def test_wrong_password_is_explained(self) -> None:
        obs = FakeObs(password="right")
        self.addCleanup(obs.close)
        status = obs_clips.ObsClipper(lambda: (obs.port, "wrong")).test()
        self.assertFalse(status["ok"])
        self.assertIn("password", status["message"])

    def test_missing_password_is_explained(self) -> None:
        obs = FakeObs(password="right")
        self.addCleanup(obs.close)
        status = obs_clips.ObsClipper(lambda: (obs.port, "")).test()
        self.assertFalse(status["ok"])
        self.assertIn("password", status["message"])

    def test_test_starts_a_replay_buffer_that_is_off(self) -> None:
        obs = FakeObs(replay_on=False)
        self.addCleanup(obs.close)
        status = obs_clips.ObsClipper(lambda: (obs.port, "")).test()
        self.assertTrue(status["ok"])
        self.assertIn("StartReplayBuffer", obs.requests)
        self.assertTrue(obs.replay_on)

    def test_clip_with_the_buffer_off_starts_it_for_next_time(self) -> None:
        obs = FakeObs(replay_on=False)
        self.addCleanup(obs.close)
        clipper = obs_clips.ObsClipper(lambda: (obs.port, ""))
        clipper.save_clip("complete", delay_s=0)
        self.assertTrue(wait_for(lambda: clipper.status["ok"] is False))
        self.assertIn("Replay Buffer was off", clipper.status["message"])
        self.assertNotIn("SaveReplayBuffer", obs.requests)
        self.assertTrue(obs.replay_on)

    def test_obs_not_running(self) -> None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()   # nothing listens there now
        status = obs_clips.ObsClipper(lambda: (port, "")).test()
        self.assertFalse(status["ok"])
        self.assertIn("Couldn't reach OBS", status["message"])


if __name__ == "__main__":
    unittest.main()
