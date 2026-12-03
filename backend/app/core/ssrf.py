"""Safe fetching of public web pages (linked content, spec §4.7.1).

Defences against server-side request forgery:
* only http/https on ports 80/443, no credentials in the URL;
* every resolved address must be public (private, loopback, link-local,
  metadata, multicast and reserved ranges are refused);
* DNS is resolved once, inside the connection itself: the socket is opened to
  an address that was just checked, so a rebinding DNS answer can't swap in an
  internal address between the check and the connect (nothing is sent first);
* every redirect hop is re-validated;
* proxies from the environment are ignored, cookies are never sent;
* size limits, a per-read timeout and an overall deadline, and only
  text/HTML-like content types are read.
"""

from __future__ import annotations

import ipaddress
import socket
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx
from httpcore._backends.sync import SyncBackend

from app.core.errors import AppError, ErrorCode

ALLOWED_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
MAX_REDIRECTS = 5
USER_AGENT = "CampaignIntelligenceBot/1.0 (+content analysis; contact: p2m)"


@dataclass(frozen=True)
class FetchResult:
    final_url: str
    status: int
    content_type: str
    text: str


def _ip_ok(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return bool(addr.is_global) and not (addr.is_multicast or addr.is_reserved or addr.is_link_local or addr.is_loopback or addr.is_private)


def validate_url(url: str, resolve: bool = True) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "Only public http(s) links can be analysed")
    if parts.username or parts.password:
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "Links with embedded credentials are not allowed")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "Only standard web ports are allowed")
    host = parts.hostname
    if host.endswith((".local", ".internal", ".localhost")) or host == "localhost":
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "Internal host names are not allowed")
    if resolve:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The link's host could not be resolved") from exc
        if not infos or not all(_ip_ok(str(i[4][0])) for i in infos):
            raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The link points to a non-public address")
    return url.strip()


class _PinnedBackend(httpcore.NetworkBackend):
    """Resolve the host, refuse unless every address is public, then connect to that exact address (TLS SNI stays the host name)."""

    def __init__(self) -> None:
        self._inner = SyncBackend()

    def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                    socket_options: Any = None) -> httpcore.NetworkStream:
        if port not in (80, 443):
            raise httpcore.ConnectError("blocked port")
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise httpcore.ConnectError("unresolvable") from exc
        ips = [str(i[4][0]) for i in infos]
        if not ips or not all(_ip_ok(ip) for ip in ips):
            raise _Blocked()
        return self._inner.connect_tcp(ips[0], port, timeout=timeout, local_address=local_address, socket_options=socket_options)

    def connect_unix_socket(self, path: str, timeout: float | None = None, socket_options: Any = None) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("unix sockets are not allowed")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class _Blocked(httpcore.ConnectError):
    pass


def _client(timeout_s: float) -> httpx.Client:
    transport = httpx.HTTPTransport(trust_env=False, retries=0)
    transport._pool = httpcore.ConnectionPool(ssl_context=httpx.create_ssl_context(), network_backend=_PinnedBackend(), retries=0)
    return httpx.Client(transport=transport, timeout=httpx.Timeout(timeout_s, connect=8.0), follow_redirects=False, trust_env=False,
                        headers={"User-Agent": USER_AGENT})


def fetch_public(url: str, max_bytes: int, timeout_s: float = 20.0, client: httpx.Client | None = None, deadline_s: float = 45.0) -> FetchResult:
    own = client is None
    http = client or _client(timeout_s)
    stop_at = time.monotonic() + deadline_s
    try:
        current = validate_url(url)
        for _ in range(MAX_REDIRECTS + 1):
            if time.monotonic() > stop_at:
                raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The page took too long to download")
            with http.stream("GET", current) as resp:
                stream = resp.extensions.get("network_stream")
                peer = stream.get_extra_info("server_addr") if stream is not None else None
                if (peer is None and own) or (peer is not None and not _ip_ok(str(peer[0]))):  # defence in depth
                    raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The link resolved to a non-public address")
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location", "")
                    current = validate_url(urljoin(current, location))
                    continue
                if resp.status_code in (401, 403):
                    raise AppError(ErrorCode.LINK_NOT_PUBLIC, "The page needs a login or blocks automated access")
                if resp.status_code >= 400:
                    raise AppError(ErrorCode.LINK_FETCH_BLOCKED, f"The page returned HTTP {resp.status_code}")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype and not ctype.startswith(ALLOWED_TYPES):
                    raise AppError(ErrorCode.LINK_FETCH_BLOCKED, f"Unsupported content type {ctype}")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    if time.monotonic() > stop_at:
                        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The page took too long to download")
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The page is larger than the fetch limit")
                text = body.decode(resp.encoding or "utf-8", errors="replace")
                return FetchResult(str(current), resp.status_code, ctype, text)
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "Too many redirects")
    except httpx.ConnectError as exc:
        if isinstance(exc.__cause__, _Blocked) or "_Blocked" in repr(exc.__context__):
            raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The link points to a non-public address") from exc
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The page could not be fetched") from exc
    except httpx.HTTPError as exc:
        raise AppError(ErrorCode.LINK_FETCH_BLOCKED, "The page could not be fetched") from exc
    finally:
        if own:
            http.close()
