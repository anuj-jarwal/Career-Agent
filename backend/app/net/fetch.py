"""HTTP access.

`api_request` talks to known job APIs. `SafeFetcher` opens arbitrary public pages: it honours robots.txt,
refuses private addresses, caps the size, and never touches portals whose terms forbid automation.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "CareerAgent/1.0 (personal job-search assistant)"

# Terms of service forbid automated access. Listings from these arrive by licensed APIs,
# the user's own job-alert emails, or by the user pasting them.
NO_AUTOMATION = (
    "linkedin.com",
    "indeed.com",
    "indeed.co.in",
    "naukri.com",
    "foundit.in",
    "foundit.com",
    "monsterindia.com",
    "wellfound.com",
    "angel.co",
    "glassdoor.com",
    "glassdoor.co.in",
    "instahyre.com",
    "ziprecruiter.com",
)


class FetchError(RuntimeError):
    pass


class BlockedPortal(FetchError):
    pass


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def on_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_blocked_portal(url: str) -> bool:
    return any(on_domain(host_of(url), d) for d in NO_AUTOMATION)


def api_request(
    client: httpx.Client, url: str, *, method: str = "GET", attempts: int = 3, **kwargs: Any
) -> httpx.Response:
    """Call a JSON API, retrying timeouts, 429 and 5xx."""
    problem = ""
    for attempt in range(attempts):
        try:
            res = client.request(method, url, **kwargs)
            if res.status_code < 400:
                return res
            problem = f"HTTP {res.status_code}"
            if res.status_code not in (429, 500, 502, 503, 504):
                break
        except httpx.HTTPError as exc:
            problem = type(exc).__name__
        if attempt + 1 < attempts:
            time.sleep(1.5 * 2**attempt)
    raise FetchError(f"{host_of(url)}: {problem}")


@dataclass
class Page:
    url: str
    html: str


def assert_public(url: str) -> None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise FetchError("That address is not valid.") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Only http and https addresses can be opened.")
    if port not in (None, 80, 443):
        raise FetchError("Unusual ports are not allowed.")
    try:
        infos = socket.getaddrinfo(parts.hostname, port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as exc:
        raise FetchError(f"{parts.hostname} could not be found.") from exc
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise FetchError("That address points to a private network.")


class SafeFetcher:
    MAX_BYTES = 2_500_000
    MAX_REDIRECTS = 5

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._live = transport is None
        self._http = httpx.Client(
            timeout=httpx.Timeout(20, connect=10),
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en"},
            follow_redirects=False,
            transport=transport,
        )
        self._robots: dict[str, RobotFileParser | None] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._http.close()

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            known, parser = origin in self._robots, self._robots.get(origin)
        if not known:
            try:
                _, body, status = self._get(f"{origin}/robots.txt")
                if status == 200:
                    parser = RobotFileParser()
                    parser.parse(body.splitlines())
            except FetchError:
                parser = None
            with self._lock:
                self._robots[origin] = parser
        return parser is None or parser.can_fetch(USER_AGENT, url)

    def _get(self, url: str) -> tuple[str, str, int]:
        for _ in range(self.MAX_REDIRECTS + 1):
            if is_blocked_portal(url):
                raise BlockedPortal(f"{host_of(url)} does not allow automated access.")
            if self._live:
                assert_public(url)  # every hop, so a redirect cannot reach a private host
            try:
                with self._http.stream("GET", url) as res:
                    if res.is_redirect:
                        url = urljoin(url, res.headers.get("location", ""))
                        continue
                    kind = res.headers.get("content-type", "text/html")
                    if not any(t in kind for t in ("html", "text", "xml", "json")):
                        raise FetchError(f"{host_of(url)} returned a file, not a page.")
                    body = bytearray()
                    for chunk in res.iter_bytes():
                        body += chunk
                        if len(body) > self.MAX_BYTES:
                            break
                    return url, bytes(body).decode(res.encoding or "utf-8", "replace"), res.status_code
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise FetchError(f"{host_of(url)}: {type(exc).__name__}") from exc
        raise FetchError(f"{host_of(url)} redirected too many times.")

    def page(self, url: str) -> Page:
        if is_blocked_portal(url):
            raise BlockedPortal(f"{host_of(url)} does not allow automated access.")
        if not self._allowed(url):
            raise FetchError(f"{host_of(url)} asks automated readers not to open this page (robots.txt).")
        final, body, status = self._get(url)
        if status >= 400:
            raise FetchError(f"{host_of(url)} answered HTTP {status}.")
        return Page(final, body)
