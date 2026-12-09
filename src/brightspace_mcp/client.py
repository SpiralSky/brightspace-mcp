"""Same-origin, GET-only D2L REST client."""

import re

import httpx

from .mcp_results import ErrorDetail, MCPFailure
from .sessions import LOGIN, cookie_jar

MAX_JSON = 16 * 1024 * 1024
MAX_FILE = 25 * 1024 * 1024
API_PATH = re.compile(r"^/d2l/api/(?:versions/?|(?:lp|le)/[0-9]+\.[0-9]+/[A-Za-z0-9_./%-]+)$")


def failure(code: str, message: str, status: int | None = None, retryable: bool = False):
    return MCPFailure(ErrorDetail(code=code, message=message, status_code=status, retryable=retryable))


class Client:
    def __init__(self, url: str, cookies: list[dict], transport=None):
        self.url = httpx.URL(url)
        self.http = httpx.AsyncClient(base_url=url, cookies=cookie_jar(cookies), timeout=20,
                                      headers={"Accept-Encoding": "identity"}, follow_redirects=False,
                                      trust_env=False, transport=transport)
        self.versions = {"lp": ["1.43"], "le": ["1.82"]}
        self.discovered = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()

    def validate_url(self, path: str | httpx.URL) -> httpx.URL:
        target = self.url.join(path)
        if (target.scheme != self.url.scheme or target.netloc != self.url.netloc
                or target.userinfo or target.fragment or not API_PATH.fullmatch(target.path)
                or ".." in target.path.split("/") or "%" in target.path):
            raise failure("invalid_response", "Brightspace supplied an invalid API continuation or file route.")
        return target

    async def fetch(self, path: str | httpx.URL, *, params=None, max_bytes=MAX_JSON) -> tuple[bytes, str]:
        target = self.validate_url(path)
        try:
            async with self.http.stream("GET", target, params=params) as response:
                status = response.status_code
                if status == 401 or 300 <= status < 400:
                    raise failure("login_required", LOGIN, status)
                if status != 200:
                    retry = status == 429 or status >= 500
                    code = {403: "denied", 404: "not_found"}.get(status, "http_error")
                    raise failure(code, f"Brightspace returned HTTP {status}.", status, retry)
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                length = response.headers.get("content-length", "")
                if length.isascii() and length.isdigit() and len(length) <= 20 and int(length) > max_bytes:
                    raise failure("too_large", "Brightspace response exceeded the local size limit.")
                body = bytearray()
                async for chunk in response.aiter_bytes(64 * 1024):
                    if len(body) + len(chunk) > max_bytes:
                        raise failure("too_large", "Brightspace response exceeded the local size limit.")
                    body.extend(chunk)
                return bytes(body), content_type
        except httpx.HTTPError:
            raise failure("unavailable", "Brightspace could not be reached. Check the host and connectivity.",
                          retryable=True) from None

    async def json(self, path, params=None):
        import json

        body, content_type = await self.fetch(path, params=params)
        try:
            return json.loads(body)
        except (ValueError, RecursionError):
            if content_type == "text/html":
                raise failure("login_required", LOGIN) from None
            raise failure("invalid_response", "Brightspace returned an invalid JSON response.") from None

    async def discover(self):
        self.discovered = True
        try:
            versions = await self.json("/d2l/api/versions/")
        except MCPFailure as exc:
            if exc.detail.status_code not in (400, 403, 404):
                raise
            return
        for row in versions if isinstance(versions, list) else []:
            if not isinstance(row, dict) or row.get("ProductCode") not in self.versions:
                continue
            product = row["ProductCode"]
            supported = row.get("SupportedVersions") or []
            if isinstance(supported, list):
                candidates = [v for v in [row.get("LatestVersion"), *reversed(supported)]
                              if isinstance(v, str) and re.fullmatch(r"[0-9]+\.[0-9]+", v)]
                self.versions[product].extend(v for v in dict.fromkeys(candidates) if v not in self.versions[product])

    async def routes(self, product, route, operation, params=None):
        attempted = set()
        while True:
            for version in self.versions[product]:
                if version in attempted:
                    continue
                attempted.add(version)
                try:
                    result = await operation(f"/d2l/api/{product}/{version}/{route}", params)
                except MCPFailure as exc:
                    if exc.detail.status_code not in (400, 404):
                        raise
                    last = exc
                else:
                    self.versions[product].remove(version)
                    self.versions[product].insert(0, version)
                    return result
            if self.discovered:
                raise last
            await self.discover()

    async def whoami(self) -> str:
        try:
            row = await self.routes("lp", "users/whoami", self.json)
        except MCPFailure as exc:
            if exc.detail.status_code == 403:
                raise failure("login_required", LOGIN, 403) from None
            raise
        user = row.get("Identifier") if isinstance(row, dict) else None
        if not isinstance(user, (str, int)) or not re.fullmatch(r"[0-9]{1,32}", str(user)):
            raise failure("invalid_response", "Brightspace whoami did not identify the signed-in user.")
        return str(user)

    async def collection(self, product, route, *, params=None, key="Items") -> list[dict]:
        async def pages(path, params):
            rows = []
            current, current_params = path, params
            seen = set()
            for _ in range(100):
                target = self.validate_url(current)
                identity = (str(target), str(current_params))
                if identity in seen:
                    break
                seen.add(identity)
                value = await self.json(target, current_params)
                batch = value
                if isinstance(value, dict):
                    batch = value.get(key, value.get("Objects") if key == "Items" else None)
                if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
                    raise failure("invalid_response", "Brightspace returned an invalid collection.")
                rows.extend(batch)
                paging = value.get("PagingInfo", {}) if isinstance(value, dict) else {}
                if not isinstance(paging, dict):
                    raise failure("invalid_response", "Brightspace returned invalid pagination metadata.")
                if isinstance(value, dict) and value.get("Next"):
                    continuation = value["Next"]
                    if not isinstance(continuation, str):
                        raise failure("invalid_response", "Brightspace returned an invalid API continuation.")
                    try:
                        current, current_params = target.join(continuation), None
                    except httpx.InvalidURL:
                        raise failure("invalid_response", "Brightspace returned an invalid API continuation.") from None
                elif paging.get("HasMoreItems"):
                    bookmark = paging.get("Bookmark")
                    if not isinstance(bookmark, (str, int)) or not bookmark:
                        raise failure("invalid_response", "Brightspace pagination is missing a bookmark.")
                    current, current_params = path, {**(params or {}), "bookmark": bookmark}
                else:
                    return rows
            raise failure("invalid_response", "Brightspace pagination failed to complete within 100 pages.")

        return await self.routes(product, route, pages, params)

    async def download(self, route: str) -> tuple[bytes, str]:
        async def fetch(path, _):
            return await self.fetch(path, max_bytes=MAX_FILE)

        return await self.routes("le", route, fetch)
