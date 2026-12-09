"""Host-bound browser cookies and private local configuration."""

import json
import os
import re
import stat
import tempfile
import time
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from urllib.parse import urlsplit

import httpx

SLUG = r"[a-z0-9][a-z0-9-]{0,63}"
SOURCE_PATTERN = rf"^brightspace(?::{SLUG})?$"
LOGIN = "Run brightspace-mcp login --url https://lms.example.edu, then brightspace-mcp sync."


def origin(value: str) -> str:
    try:
        url = httpx.URL(value)
        if (url.scheme == "https" and url.host and not url.userinfo
                and url.raw_path == b"/" and not url.fragment and "\\" not in value):
            return str(url).rstrip("/")
    except (httpx.InvalidURL, ValueError):
        pass
    raise ValueError("Brightspace URLs must be HTTPS origins, such as https://lms.example.edu.")


def private_dir(path: Path) -> Path:
    path = path.expanduser().absolute()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.is_symlink() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("The Brightspace data directory must be private (chmod 700) and must not be a symlink.")
    return path


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
        if isinstance(value, dict):
            return value
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        pass
    raise ValueError(f"Invalid or unreadable {path.name}.") from None


class Settings:
    def __init__(self, url: str | None = None, source: str = "default"):
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        self.data = Path(os.environ.get("BRIGHTSPACE_DATA_DIR") or base / "brightspace-mcp").expanduser().absolute()
        self.path = self.data / "sessions.json"
        self.sessions = {}
        if self.path.exists() or self.path.is_symlink():
            private_dir(self.data)
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("sessions.json must be a private regular file (chmod 600).")
            self.sessions = read_json(self.path)
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        config = read_json(base / "brightspace-mcp/config.json")
        try:
            hosts = dict(config.get("hosts", {}))
            hosts.update(json.loads(os.environ.get("BRIGHTSPACE_HOSTS", "{}")))
            self.hosts = {key: value["url"] for key, value in self.sessions.items()}
            self.hosts.update(hosts)
            if default := config.get("url"):
                self.hosts["default"] = default
            if default := os.environ.get("BRIGHTSPACE_URL"):
                self.hosts["default"] = default
            if url:
                self.hosts[source] = url
            if any(not re.fullmatch(SLUG, slug) for slug in self.hosts):
                raise ValueError
            self.hosts = {slug: origin(value) for slug, value in self.hosts.items()}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ValueError("Configure Brightspace hosts as a JSON object of slugs and HTTPS origins.") from None

    def session(self, slug: str) -> dict:
        saved = self.sessions.get(slug, {})
        return saved if saved.get("url") == self.hosts[slug] else {}

    def save(self, slug: str, url: str, cookies: list[dict], user: str) -> None:
        private_dir(self.data)
        # Serialize updates so simultaneous logins to different hosts keep both sessions.
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.data / "sessions.lock.db")) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            sessions = read_json(self.path)
            sessions[slug] = {"url": url, "cookies": cookies, "user": user}
            with tempfile.NamedTemporaryFile(mode="w", dir=self.data, delete=False) as file:
                pending = Path(file.name)
                try:
                    json.dump(sessions, file)
                    file.flush()
                    os.fsync(file.fileno())
                    file.close()
                    pending.replace(self.path)
                finally:
                    pending.unlink(missing_ok=True)
            self.sessions = sessions


def parse_cookies(text: str, url: str) -> list[dict]:
    """Accept Playwright/storage-state JSON, browser exports, cookie jars and Cookie headers."""
    text = text.strip()
    if text.startswith(("{", "[")):
        try:
            raw = json.loads(text)
        except ValueError:
            raise ValueError("The session cookie JSON is invalid.") from None
        if isinstance(raw, dict):
            raw = raw.get("cookies", [dict(name=k, value=v) for k, v in raw.items()])
    elif "\t" in text:
        raw = []
        for line in text.splitlines():
            line = line.removeprefix("#HttpOnly_")
            if not line or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) != 7:
                raise ValueError("The Netscape cookie jar is invalid.")
            domain, _, path, secure, expires, name, value = fields
            raw.append(dict(domain=domain, path=path, secure=secure == "TRUE",
                            expires=expires, name=name, value=value))
    else:
        header = re.sub(r"(?i)^cookie:\s*", "", text)
        raw = [dict(zip(("name", "value"), part.strip().split("=", 1), strict=False))
               for part in header.split(";") if part.strip()]
    host = urlsplit(url).hostname
    result = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name, value = item.get("name"), item.get("value")
        domain = str(item.get("domain", host)).lower()
        path = item.get("path", "/")
        if not (isinstance(name, str) and re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                and isinstance(value, str) and re.fullmatch(r"[\x21-\x3a\x3c-\x7e]*", value)
                and value.isascii() and isinstance(path, str) and path.startswith("/")
                and (host == domain.lstrip(".") or
                     (domain.startswith(".") and host.endswith(domain)))):
            continue
        try:
            expires = int(float(item.get("expires", item.get("expirationDate")) or 0))
        except (ValueError, TypeError, OverflowError):
            continue
        if expires > 0 and expires <= time.time():
            continue
        result.append(dict(name=name, value=value, domain=host, path=path, expires=max(0, expires)))
    if not result:
        raise ValueError("No usable session cookies were found for the selected Brightspace host.")
    return result


def cookie_jar(cookies: list[dict]) -> CookieJar:
    jar = CookieJar()
    for item in cookies:
        expires = item["expires"] or None
        jar.set_cookie(Cookie(0, item["name"], item["value"], None, False, item["domain"], False,
                              False, item["path"], True, True, expires, expires is None, None, None, {}))
    return jar


def browser_cookies(url: str) -> list[dict]:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise ValueError("Install the browser extra and run playwright install chromium first.") from None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            context = browser.new_context()
            context.new_page().goto(url, wait_until="domcontentloaded")
            input("Sign in in Chromium, then press Enter here to import the session. ")
            return parse_cookies(json.dumps(context.cookies()), url)
    except Error:
        raise ValueError("Browser sign-in could not start or finish. Check Chromium installation or import cookies.") from None
