"""HTTP session with TAFE Channel: sign-in, cookies, time limits, retries and session-expiry detection.

READ-ONLY: this module only signs in and sends the same search requests the portal's own pages send.
The login is given by the caller (see services/tafe_login.py) and sent only to TAFE's sign-in form. It is never logged.
"""
import logging
import time
from datetime import datetime
from pathlib import Path

import httpx

from ...config import get_settings, on_vercel
from .jsf import SessionExpired, TafeError, TafePageError, clean, has_login_form, looks_expired, sanitize_debug, soup

log = logging.getLogger("tafe")


class TafeLoginError(TafeError):
    pass


class TafeRejected(TafeLoginError):
    """TAFE answered, and refused the user name or password."""


class OutOfTime(Exception):
    """The time this call may use is nearly over. The sync saves its place and continues in the next call."""


AJAX_HEADERS = {"X-Requested-With": "XMLHttpRequest", "Faces-Request": "partial/ajax",
                "Accept": "text/xml, application/xml, text/javascript, */*"}


class TafeClient:
    def __init__(self, deadline: float | None = None, note=None, login=None):
        """login: anything with .user and .password; without it TAFE_USER / TAFE_PASS from the settings."""
        s = get_settings()
        if login is None and not s.tafe_configured:
            raise TafeLoginError("TAFE Channel is not set up: enter the TAFE login on the TAFE sync page.")
        self._user = login.user if login is not None else s.tafe_user.strip()
        self._password = login.password if login is not None else s.tafe_pass
        self.base = s.tafe_url.rstrip("/")
        self.deadline = deadline
        self.note = note or (lambda msg: None)
        self.tries = max(1, int(s.tafe_tries))
        self.timeout = float(s.tafe_timeout_seconds)
        self.requests = 0
        self.logged_in = False
        self.last_url = ""   # the address of the last reply (after redirects)
        self.tips_page = None   # the TIPS list (reader.TipsList) opened last: opening another one closes it
        self.http = httpx.Client(base_url=self.base, follow_redirects=True, timeout=self.timeout,
                                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RejectionHub/1.0",
                                          "Accept-Language": "en-IN,en;q=0.9"})

    def close(self):
        self.http.close()

    def url(self, path: str) -> str:
        return path if path.startswith("http") else self.base + path

    # ------------------------------------------------------------ time
    def time_left(self) -> float:
        return float("inf") if self.deadline is None else self.deadline - time.monotonic()

    def check_time(self, need: float = 20.0) -> None:
        if self.time_left() < need:
            raise OutOfTime()

    # ------------------------------------------------------------ requests
    def _send(self, method: str, path: str, *, data=None, headers=None) -> httpx.Response:
        last = None
        for attempt in range(1, self.tries + 1):
            self.check_time(15)
            timeout = min(self.timeout, max(5.0, self.time_left() - 8))
            try:
                self.requests += 1
                r = self.http.request(method, self.url(path), data=data, headers=headers, timeout=timeout)
                if r.status_code >= 500 and attempt < self.tries:
                    last = TafePageError(f"TAFE answered with an error ({r.status_code}).")
                    time.sleep(2)
                    continue
                if r.status_code >= 400:
                    raise TafePageError(f"TAFE answered with an error ({r.status_code}).")
                self.last_url = str(r.url)
                return r
            except httpx.TimeoutException:
                last = TafePageError(f"TAFE did not answer within {int(timeout)} seconds.")
            except httpx.TransportError as e:
                last = TafePageError(f"Could not reach TAFE Channel ({type(e).__name__}). TAFE only answers "
                                     "computers and servers in India.")
            if attempt < self.tries:
                self.note(f"retrying after: {last}")
                time.sleep(2)
        raise last or TafePageError("TAFE Channel did not answer.")

    def get(self, path: str) -> str:
        text = self._send("GET", path).text
        self._check_page(text, path)
        return text

    def post(self, path: str, fields: dict, ajax: bool = False) -> str:
        r = self._send("POST", path, data=fields, headers=AJAX_HEADERS if ajax else None)
        text = r.text
        if not ajax:
            self._check_page(text, path)
        return text

    def _check_page(self, text: str, where: str) -> None:
        if self.logged_in and (looks_expired(text) or has_login_form(text)):
            self.logged_in = False
            raise SessionExpired("The TAFE Channel session expired.")

    # ------------------------------------------------------------ sign in
    def login(self) -> None:
        page = self._send("GET", "/").text
        form = None
        for tag in soup(page).find_all("form"):
            if tag.find("input", attrs={"type": lambda t: (t or "").lower() == "password"}):
                form = tag
                break
        if form is None:
            if not has_login_form(page) and ("logout" in page.lower() or "log out" in page.lower()):
                self.logged_in = True
                return
            self.debug("login-page", page)
            raise TafeLoginError("The TAFE Channel sign-in page was not found. The site may be down or changed.")
        fields = {}
        user_name = pass_name = submit = None
        for el in form.find_all("input"):
            kind = (el.get("type") or "text").lower()
            name = el.get("name")
            if not name:
                continue
            if kind == "hidden":
                fields[name] = el.get("value") or ""
            elif kind == "password" and not pass_name:
                pass_name = name
            elif kind in ("text", "email") and not user_name:
                user_name = name
            elif kind == "submit" and not submit:
                submit = (name, el.get("value") or "Log In")
        fields[user_name or "username"] = self._user
        fields[pass_name or "password"] = self._password
        name, value = submit or ("submit_login", "Log In")
        fields[name] = value
        action = form.get("action") or "/"
        r = self._send("POST", action if action.startswith(("http", "/")) else "/" + action, data=fields)
        if has_login_form(r.text):
            msg = clean(" ".join(t.get_text(" ") for t in soup(r.text).select(".error, .portlet-msg-error, .errorMessage")))
            self.debug("login-failed", r.text)
            for secret in (self._password, self._user):   # in case TAFE repeats what was typed
                msg = msg.replace(secret, "***") if secret else msg
            raise TafeRejected("TAFE Channel did not accept the sign-in. Check the TAFE user name and password"
                               + (f" (TAFE says: {msg[:120]})" if msg else "") + ".")
        self.logged_in = True
        self.note("signed in to TAFE Channel")

    # ------------------------------------------------------------ debugging
    def debug(self, name: str, text: str) -> None:
        """PC only, and only when TAFE_DEBUG_DIR is set: keep the LAYOUT of an odd TAFE reply (no texts, values,
        links or tokens - see sanitize_debug) so the reader can be fixed."""
        s = get_settings()
        if on_vercel() or not s.tafe_debug_dir:
            return
        try:
            folder = s.path(s.tafe_debug_dir)
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            (Path(folder) / f"{stamp}-{name}.html").write_text(sanitize_debug(text), encoding="utf-8")
            files = sorted(Path(folder).glob("*.html"))
            for old in files[:-20]:   # keep the last 20
                old.unlink(missing_ok=True)
        except OSError:
            pass
