"""Tracker: your levels in a Google Sheet (off until you connect it).

GD Quiet signs in to Google (only to edit spreadsheets), then either makes a new
sheet from the GD Quiet template or uses one you already have, and fills in each
level's name, best from 0, start-position best, attempts and difficulty.

What it writes, and what it never touches:
  - It only writes the Level, Best from 0, StartPOS best, Attempts and Difficulty
    columns (found by their headers), and adds rows below the last level.
  - Numbers only go up: a best or attempt count you typed that's higher is kept.
  - A cell holding anything else (a video link, a note) is left alone.
  - It never deletes rows, and never changes Status, Rated or any other column.

plan_sync() decides all of that without the network, so it's tested on its own.

Sign-in is Google's flow for installed apps: the browser opens Google's page,
which sends the answer back to a one-time listener on 127.0.0.1, with PKCE.
The client ID and secret are filled in by the release workflow (for an installed
app Google doesn't treat the secret as secret: PKCE protects the sign-in).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable

try:
    import google_config
except Exception:   # pragma: no cover
    google_config = None   # type: ignore[assignment]

SCOPE = "https://www.googleapis.com/auth/spreadsheets"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
TIMEOUT_S = 20.0
SIGN_IN_WAIT_S = 300.0
TEMPLATE_ROWS = 500          # rows given the Status/Rated/sort formulas in a new sheet


def client_settings() -> tuple[str, str]:
    cid = os.environ.get("GDQUIET_GOOGLE_CLIENT_ID") or getattr(google_config, "GOOGLE_CLIENT_ID", "") or ""
    secret = os.environ.get("GDQUIET_GOOGLE_CLIENT_SECRET") or getattr(google_config, "GOOGLE_CLIENT_SECRET", "") or ""
    return cid.strip(), secret.strip()


class SheetsError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def build_auth_url(client_id: str, redirect_uri: str, challenge: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPE,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
        "access_type": "offline", "prompt": "consent",
    })


def _form_post(url: str, fields: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            detail = {}
        raise SheetsError(str(detail.get("error_description") or detail.get("error") or f"HTTP {exc.code}"), exc.code)


class _Callback(BaseHTTPRequestHandler):
    result: dict[str, str] = {}
    state = ""

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        if "code" not in query and "error" not in query:
            self.send_response(404)
            self.end_headers()
            return
        type(self).result = query
        # Only what this page can tell: the code still has to be traded in. It said
        # "connected" before, even with the Sheets box unticked or a stale tab.
        if "code" not in query:
            body = "<h2>Google sign-in was cancelled.</h2><p>You can close this tab.</p>"
        elif self.state and query.get("state") != self.state:
            body = "<h2>This sign-in didn't match.</h2><p>Close this tab and try again from GD Quiet.</p>"
        elif SCOPE not in str(query.get("scope") or "").split():
            body = ("<h2>GD Quiet needs permission to edit your spreadsheets.</h2>"
                    "<p>Close this tab and sign in again from GD Quiet, ticking the box on Google's page.</p>")
        else:
            body = "<h2>Almost done.</h2><p>You can close this tab: GD Quiet finishes connecting to Google Sheets.</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<!doctype html><meta charset=utf-8><title>GD Quiet</title><body style='font-family:system-ui;background:#1a1b1e;color:#eceff4;padding:40px'>{body}".encode())

    def log_message(self, format: str, *args: Any) -> None:   # no request logging
        pass


def sign_in(open_browser: Callable[[str], Any], cancel: threading.Event) -> str:
    """Runs Google's sign-in; returns the refresh token. Raises SheetsError."""
    client_id, client_secret = client_settings()
    if not client_id:
        raise SheetsError("Google sign-in isn't set up in this version of GD Quiet.")
    verifier, challenge = make_pkce_pair()
    state = secrets.token_urlsafe(16)
    handler = type("Callback", (_Callback,), {"result": {}, "state": state})
    server = HTTPServer(("127.0.0.1", 0), handler)   # any free port: Google allows it for installed apps
    server.timeout = 0.5
    redirect = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        open_browser(build_auth_url(client_id, redirect, challenge, state))
        deadline = time.monotonic() + SIGN_IN_WAIT_S
        while not handler.result and not cancel.is_set() and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    result = handler.result
    if cancel.is_set():
        raise SheetsError("Sign-in cancelled.")
    if not result:
        raise SheetsError("Sign-in timed out. Try again.")
    if result.get("state") != state:
        raise SheetsError("Sign-in didn't match. Try again.")
    if "code" not in result:
        raise SheetsError("Google sign-in was cancelled." if result.get("error") == "access_denied"
                          else f"Google said: {result.get('error', 'unknown error')}")
    tokens = _form_post(TOKEN_URL, {
        "client_id": client_id, "client_secret": client_secret, "code": result["code"], "code_verifier": verifier,
        "grant_type": "authorization_code", "redirect_uri": redirect,
    })
    if SCOPE not in str(tokens.get("scope", "")).split():
        raise SheetsError("GD Quiet needs permission to edit your spreadsheets. Tick the box on Google's page.")
    refresh = str(tokens.get("refresh_token") or "")
    if not refresh:
        raise SheetsError("Google didn't send a sign-in that lasts. Try again.")
    return refresh


def revoke(refresh_token: str) -> None:
    try:
        _form_post(REVOKE_URL, {"token": refresh_token})
    except Exception:
        pass   # signed out on this PC either way


class Google:
    """An access token kept fresh from the refresh token."""

    def __init__(self, refresh_token: str) -> None:
        self.refresh_token = refresh_token
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    def token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires - 60:
                return self._token
            client_id, client_secret = client_settings()
            try:
                data = _form_post(TOKEN_URL, {"client_id": client_id, "client_secret": client_secret,
                                              "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
            except SheetsError as exc:
                if exc.status in (400, 401):
                    raise SheetsError("Google signed GD Quiet out. Connect Google again.", 401)
                raise
            self._token = str(data.get("access_token") or "")
            self._expires = time.time() + float(data.get("expires_in") or 3600)
            return self._token

    def call(self, method: str, url: str, body: Any = None, retried: bool = False) -> Any:
        req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {self.token()}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                msg = json.loads(exc.read().decode("utf-8") or "{}").get("error", {}).get("message", "")
            except Exception:
                msg = ""
            if exc.code == 404:
                raise SheetsError("That sheet wasn't found. Check the link.", 404)
            if exc.code == 403:
                raise SheetsError("Your Google account can't edit that sheet. Use one you own or can edit.", 403)
            if exc.code == 401:
                self._token = ""
                if not retried:
                    # An access token can stop working before its time: get a new one
                    # and try once more, rather than say you were signed out.
                    return self.call(method, url, body, retried=True)
                raise SheetsError("Google signed GD Quiet out. Connect Google again.", 401)
            raise SheetsError(msg or f"Google Sheets error {exc.code}", exc.code)
        except urllib.error.URLError:
            raise SheetsError("Couldn't reach Google. Check your internet.")

    # ---- Sheets ----

    def sheet_info(self, sheet_id: str) -> dict[str, Any]:
        data = self.call("GET", f"{SHEETS}/{sheet_id}?fields=properties.title,sheets.properties(sheetId,title)")
        return {"title": data.get("properties", {}).get("title", ""),
                "tabs": [{"id": s["properties"]["sheetId"], "title": s["properties"]["title"]} for s in data.get("sheets", [])]}

    def values(self, sheet_id: str, rng: str, render: str = "FORMATTED_VALUE") -> list[list[Any]]:
        q = urllib.parse.urlencode({"valueRenderOption": render})
        data = self.call("GET", f"{SHEETS}/{sheet_id}/values/{urllib.parse.quote(rng)}?{q}")
        return data.get("values", [])

    def write(self, sheet_id: str, data: list[dict[str, Any]]) -> None:
        if data:
            self.call("POST", f"{SHEETS}/{sheet_id}/values:batchUpdate", {"valueInputOption": "USER_ENTERED", "data": data})

    def create_from_template(self, title: str, tab: str) -> tuple[str, str]:
        """A new spreadsheet laid out like the GD Quiet template. Returns (id, link)."""
        made = self.call("POST", SHEETS, {"properties": {"title": title}, "sheets": [{"properties": {
            "title": tab, "gridProperties": {"frozenRowCount": 1, "rowCount": TEMPLATE_ROWS + 1, "columnCount": 12}}}]})
        sheet_id = made["spreadsheetId"]
        tab_id = made["sheets"][0]["properties"]["sheetId"]
        self.call("POST", f"{SHEETS}/{sheet_id}:batchUpdate", {"requests": template_requests(tab_id)})
        self.write(sheet_id, [{"range": f"{a1_tab(tab)}!A1:H{TEMPLATE_ROWS + 1}", "values": template_values()}])
        return sheet_id, made.get("spreadsheetUrl") or f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def parse_sheet_id(link: str) -> str | None:
    """The spreadsheet ID from a Google Sheets link (or the ID itself)."""
    text = str(link or "").strip()
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", text)
    if m:
        return m.group(1)
    return text if re.fullmatch(r"[A-Za-z0-9_-]{30,}", text) else None


# ---------------------------------------------------------------------------
# The template (headers, dropdown, formulas, colors: no one's levels)
# ---------------------------------------------------------------------------

HEADERS = ["Level", "Best from 0\n(link video if possible)", "StartPOS Best\n(link video if possible)", "Attempts",
           "Difficulty", "Status", "Rated (top #)\nWebsite", "Sort"]
SHEET_DIFFICULTIES = ["Easy", "Normal", "Hard", "Harder", "Insane", "Demon", "Easy 😈", "Medium 😈", "Hard 😈",
                      "Insane 😈", "Extreme 😈"]


def row_formulas(r: int) -> list[str]:
    """Status, Rated and the hidden sort key for row r (the template's formulas)."""
    status = (f'=IF(B{r}=100, "Finished", IF(OR(C{r}="", C{r}="-", NOT(ISNUMBER(B{r}))), "Not ready", '
              f'IFERROR(IF(VALUE(REGEXEXTRACT(TO_TEXT(C{r}), "\\d+")) <= B{r}, "Ready", "Not ready"), '
              f'IF(VALUE(C{r}) <= B{r}, "Ready", "Not ready"))))')
    rated = f'=IF(LEFT(LOWER(TRIM(E{r})),7)="extreme", "", "-")'
    order = ", ".join(f'"{d.lower()}"' for d in SHEET_DIFFICULTIES)
    sort = (f"=LET(diff, LOWER(TRIM(E{r})), baseOrder, IFERROR(MATCH(diff, {{{order}}}, 0), 99), "
            f"rated, IFERROR(VALUE(G{r}), 0), IF(AND(diff=\"extreme 😈\", rated>0), baseOrder + 1/rated, baseOrder))")
    return [status, rated, sort]


def template_values() -> list[list[str]]:
    return [HEADERS] + [["", "", "", "", ""] + row_formulas(r) for r in range(2, TEMPLATE_ROWS + 2)]


def _rgb(r: float, g: float, b: float) -> dict[str, float]:
    return {"red": r, "green": g, "blue": b}


def template_requests(tab_id: int) -> list[dict[str, Any]]:
    rows = {"sheetId": tab_id, "startRowIndex": 1, "endRowIndex": TEMPLATE_ROWS + 1}
    return [
        {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "wrapStrategy": "WRAP",
                                                       "verticalAlignment": "MIDDLE"}},
                        "fields": "userEnteredFormat(textFormat,wrapStrategy,verticalAlignment)"}},
        {"repeatCell": {"range": {**rows, "startColumnIndex": 0, "endColumnIndex": 7},
                        "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT", "wrapStrategy": "WRAP"}},
                        "fields": "userEnteredFormat(horizontalAlignment,wrapStrategy)"}},
        {"updateDimensionProperties": {"range": {"sheetId": tab_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                                       "properties": {"pixelSize": 200}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": tab_id, "dimension": "COLUMNS", "startIndex": 1, "endIndex": 7},
                                       "properties": {"pixelSize": 130}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": tab_id, "dimension": "COLUMNS", "startIndex": 7, "endIndex": 8},
                                       "properties": {"hiddenByUser": True}, "fields": "hiddenByUser"}},
        {"setDataValidation": {"range": {**rows, "startColumnIndex": 4, "endColumnIndex": 5}, "rule": {
            "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": d} for d in SHEET_DIFFICULTIES]},
            "showCustomUi": True, "strict": True}}},
        {"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [{**rows, "startColumnIndex": 0, "endColumnIndex": 7}],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=$F2="Finished"'}]},
                            "format": {"backgroundColor": _rgb(0.851, 0.918, 0.827)}}}}},
        {"addConditionalFormatRule": {"index": 1, "rule": {
            "ranges": [{**rows, "startColumnIndex": 0, "endColumnIndex": 7}],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=$F2="Ready"'}]},
                            "format": {"backgroundColor": _rgb(1.0, 0.949, 0.8)}}}}},
    ]


# ---------------------------------------------------------------------------
# What to write (no network)
# ---------------------------------------------------------------------------

_MAIN_DEMON_IDS = {"14", "18", "20"}   # Clubstep, Theory of Everything 2, Deadlocked: plain "Demon"
DIFFICULTY_TO_SHEET = {
    "easy": "Easy", "normal": "Normal", "hard": "Hard", "harder": "Harder", "insane": "Insane",
    "easy_demon": "Easy 😈", "medium_demon": "Medium 😈", "hard_demon": "Hard 😈", "insane_demon": "Insane 😈",
    "extreme_demon": "Extreme 😈",
}
DEMONS = {"easy_demon", "medium_demon", "hard_demon", "insane_demon", "extreme_demon"}


def sheet_difficulty(level: dict[str, Any]) -> str:
    diff = str(level.get("difficulty") or "")
    if diff in DEMONS and str(level.get("level_id") or "") in _MAIN_DEMON_IDS:
        return "Demon"
    return DIFFICULTY_TO_SHEET.get(diff, "")


def find_columns(header: list[Any]) -> dict[str, int]:
    """Which column holds what, from the header row's text."""
    cols: dict[str, int] = {}
    for i, cell in enumerate(header):
        text = re.sub(r"\s+", " ", str(cell or "")).strip().lower()
        if not text:
            continue
        if "startpos" in text.replace(" ", "") or "start pos" in text or "start position" in text:
            cols.setdefault("startpos", i)
        elif text.startswith("best") or "best from" in text:
            cols.setdefault("best", i)
        elif text.startswith("attempt"):
            cols.setdefault("attempts", i)
        elif text.startswith("dif"):
            cols.setdefault("difficulty", i)
        elif re.match(r"level\s*(?:id|#|no\b|number|code)", text):
            continue   # "Level ID" is not the name column (names were written into it)
        elif text.startswith("level") or text in ("name", "level name"):
            cols.setdefault("name", i)
    return cols


def a1_tab(tab: str) -> str:
    """A tab name quoted for an A1 range: a ' inside is doubled ("Kody's levels")."""
    return "'" + str(tab).replace("'", "''") + "'"


_HYPERLINK_RE = re.compile(r'^=\s*HYPERLINK\(\s*("(?:[^"]|"")*")\s*([,;])', re.IGNORECASE)


def _keep_link(formula: Any, value: Any) -> Any:
    """A new value for a cell, keeping its =HYPERLINK(...) video link if it had one.

    None: the cell holds some other formula, so it's left alone."""
    text = str(formula or "").strip()
    if not text.startswith("="):
        return value
    m = _HYPERLINK_RE.match(text)
    if not m:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A number stays a number: the template's Status column checks ISNUMBER and =100.
        return f"=HYPERLINK({m.group(1)}{m.group(2)} {value})"
    label = str(value).replace('"', '""')
    return f'=HYPERLINK({m.group(1)}{m.group(2)} "{label}")'


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _plain_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().rstrip("%").strip()
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")    # "1,234": a thousands separator
    try:
        return float(text) if text else None
    except ValueError:
        return None


def _blank(value: Any) -> bool:
    return str(value if value is not None else "").strip() in ("", "-")


def _fmt(n: float) -> int | float:
    return int(n) if float(n).is_integer() else round(float(n), 2)


def _norm(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").casefold())


def plan_sync(header: list[Any], rows: list[list[Any]], levels: list[dict[str, Any]], opts: dict[str, Any],
              memory: dict[str, Any], tab: str, formulas_in: list[list[Any]] | None = None) -> dict[str, Any]:
    """Which cells to write so the sheet has GD Quiet's levels.

    header, rows: the sheet's values (row 1, then rows 2 and on). levels: GD Quiet's
    levels, each {key, name, level_id, best, sp_start, attempts, gd_attempts, difficulty, beaten}.
    opts: add ("played" | "demons" | "beaten" | "none"), best, startpos, attempts, difficulty (bools).
    memory: {level key: {"attempts": the count last written}} so new attempts are added
    to a total you typed. Returns {data: [...value ranges...], memory, added, updated, changes}.
    """
    cols = find_columns(header)
    if "name" not in cols:
        raise SheetsError("Couldn't find a Level column in the sheet's first row.")
    name_col = cols["name"]
    index: dict[str, int] = {}
    last_row = 1
    for i, row in enumerate(rows, start=2):
        name = row[name_col] if name_col < len(row) else ""
        if str(name or "").strip():
            index.setdefault(_norm(name), i)
            last_row = i
    data: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    new_memory = dict(memory)
    added = updated = 0

    written: dict[tuple[int, str], Any] = {}

    def cell(r: int, key: str) -> Any:
        # What this sync already wrote there counts: two levels with the same
        # name share a row, and the second must build on the first's numbers.
        if (r, key) in written:
            return written[(r, key)]
        row = rows[r - 2] if 0 <= r - 2 < len(rows) else []
        c = cols.get(key)
        return row[c] if c is not None and c < len(row) else ""

    def formula(r: int, key: str) -> Any:
        row = (formulas_in or [])[r - 2] if 0 <= r - 2 < len(formulas_in or []) else []
        c = cols.get(key)
        return row[c] if c is not None and c < len(row) else ""

    def put(r: int, key: str, value: Any) -> bool:
        out = value if (r, key) in written else _keep_link(formula(r, key), value)
        if out is None:
            return False
        written[(r, key)] = value
        data.append({"range": f"{a1_tab(tab)}!{_col(cols[key])}{r}", "values": [[out]]})
        return True

    def wanted(lv: dict[str, Any]) -> bool:
        mode = opts.get("add", "played")
        if mode == "none":
            return False
        if mode == "demons":
            return str(lv.get("difficulty") or "") in DEMONS
        if mode == "beaten":
            return bool(lv.get("beaten"))
        return bool((lv.get("best") or 0) > 0 or (lv.get("attempts") or 0) > 0 or (lv.get("gd_attempts") or 0) > 0
                    or lv.get("sp_start") is not None)

    next_row = last_row + 1
    for lv in levels:
        name = str(lv.get("name") or "").strip()
        if not name:
            continue
        best = lv.get("best")
        sp = lv.get("sp_start")
        total = lv.get("gd_attempts")
        ours = int(lv.get("attempts") or 0)
        diff = sheet_difficulty(lv)
        row = index.get(_norm(name))
        what: list[str] = []
        if row is None:
            if not wanted(lv):
                continue
            row = next_row
            next_row += 1
            index[_norm(name)] = row
            put(row, "name", name)
            if "best" in cols and opts.get("best", True) and best is not None:
                put(row, "best", _fmt(best))
            if "startpos" in cols and opts.get("startpos", True):
                put(row, "startpos", f"{_fmt(sp)}-100" if sp is not None else "-")
            if "attempts" in cols and opts.get("attempts", True) and (total or ours):
                put(row, "attempts", int(total or ours))
            if "difficulty" in cols and opts.get("difficulty", True) and diff:
                put(row, "difficulty", diff)
            if formulas_in is not None and cols == {"name": 0, "best": 1, "startpos": 2, "attempts": 3, "difficulty": 4}:
                # Rows past the template's formulas get them too (Status, Rated, sort).
                have = formulas_in[row - 2] if 0 <= row - 2 < len(formulas_in) else []
                if not any(str(v or "").startswith("=") for v in have[5:8]):
                    data.append({"range": f"{a1_tab(tab)}!F{row}:H{row}", "values": [row_formulas(row)]})
            new_memory[lv["key"]] = {"attempts": ours}
            added += 1
            changes.append({"level": name, "row": row, "what": ["added"]})
            continue
        # A row that's there: only fill blanks and raise numbers.
        if "best" in cols and opts.get("best", True) and best is not None:
            have = cell(row, "best")
            n = _plain_number(have)
            if (_blank(have) or n is not None) and (n is None or best > n + 1e-9):
                if put(row, "best", _fmt(best)):
                    what.append(f"best {_fmt(best)}%")
        if "startpos" in cols and opts.get("startpos", True) and sp is not None:
            have = str(cell(row, "startpos") or "").strip()
            m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%?\s*-\s*100\s*%?", have)
            if _blank(have) or (m and sp < float(m.group(1)) - 1e-9):
                if put(row, "startpos", f"{_fmt(sp)}-100"):
                    what.append(f"start pos {_fmt(sp)}-100")
        if "attempts" in cols and opts.get("attempts", True):
            have = cell(row, "attempts")
            n = _plain_number(have)
            if _blank(have) or n is not None:
                if total:
                    target = max(int(total), int(n or 0))       # GD's own count from game memory
                else:
                    last = (memory.get(lv["key"]) or {}).get("attempts")
                    if n is None:
                        target = ours
                    elif isinstance(last, int):
                        target = int(n) + max(0, ours - last)   # add the attempts since last time
                    else:
                        target = int(n)                         # first time: start counting from here
                if n is None or target != int(n):
                    if target and put(row, "attempts", target):
                        what.append(f"attempts {target}")
            new_memory[lv["key"]] = {"attempts": ours}
        if "difficulty" in cols and opts.get("difficulty", True) and diff and _blank(cell(row, "difficulty")):
            if put(row, "difficulty", diff):
                what.append(diff)
        if what:
            updated += 1
            changes.append({"level": name, "row": row, "what": what})
    return {"data": data, "memory": new_memory, "added": added, "updated": updated, "changes": changes}
