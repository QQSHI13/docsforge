"""Guarded HTTP fetching for URLs that come from untrusted input.

Two plugins download remote bytes during a build, and both were carrying their
own drifting copy of the same guards:

- the privacy plugin vendors every external asset a page points at (the page is
  author-controlled, so a docs PR could otherwise make the build read
  `http://127.0.0.1:port/…` or the cloud metadata address and publish it)
- the social plugin downloads fonts listed in a Google Fonts manifest (a third
  party's response body, cached and fed to `ImageFont`)

This module holds the union of the good behavior in one place: a private/link-
local/loopback/metadata address check, per-hop redirect re-validation (including
an https -> http downgrade block), and a hard cap on both the size and the total
time of the transfer.
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter

from docsforge.exceptions import PluginError

# A browser-ish user agent: several CDNs serve different (or no) content to
# unknown clients.
USER_AGENT = " ".join([
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "AppleWebKit/537.36 (KHTML, like Gecko)",
    "Chrome/98.0.4758.102 Safari/537.36",
])

# Per-request (connect, read) timeouts. This bounds one socket operation, not
# the transfer as a whole - see `deadline`.
DEFAULT_TIMEOUT = 10
# Hard cap on the total time spent fetching one resource, checked between
# chunks, so a slow-drip server cannot stall a build indefinitely.
DEFAULT_DEADLINE = 60
DEFAULT_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
CHUNK_SIZE = 8192
# Internal header carrying the validated IP for one hop; popped by the adapter
# before the request hits the wire so each thread's hop keeps its own pin.
_PIN_HEADER = "X-DocsForge-Pin-IP"


# Which guard refused or ended the fetch. Callers phrase the same refusal
# differently (an asset vendor vs. a font download), so the reason travels with
# the error instead of being re-derived from its message.
SCHEME = "scheme"
INTERNAL = "internal"
DOWNGRADE = "downgrade"
REDIRECTS = "redirects"
SIZE = "size"
DEADLINE = "deadline"
HTTP = "http"


class FetchError(PluginError):
    """A guarded fetch refused the URL or did not complete.

    A `PluginError` because both callers report a failed fetch as a plugin
    problem (a skipped asset, a skipped card) rather than aborting the build.
    """

    def __init__(self, message: str, *, kind: str = HTTP) -> None:
        super().__init__(message)
        self.kind = kind


def _is_internal_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        # Also covers CGNAT (100.64.0.0/10) and other non-global ranges.
        or not ip.is_global
    )


def _resolved_ips(hostname: str | None) -> list[str] | None:
    """Resolve *hostname* to deduplicated IPs, or None if unresolvable."""
    if not hostname:
        return []
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return None
    ips = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        ips.append(str(ip))
    return list(dict.fromkeys(ips))


def is_internal_host(hostname: str | None) -> bool:
    """True when *hostname* resolves to a non-public address.

    Every resolved address is checked, not just the first: a host with both a
    public and a private A record must still be rejected. An unresolvable host
    is NOT treated as internal - the request fails on its own terms instead of
    reporting a misleading "internal host" error. A missing hostname is
    treated as internal, since it cannot be validated at all.
    """
    if not hostname:
        return True
    ips = _resolved_ips(hostname)
    if ips is None:
        return False
    return any(_is_internal_ip(ipaddress.ip_address(a)) for a in ips)


class _PinnedHTTPAdapter(HTTPAdapter):
    """Connect to the validated IP for each hop, never re-resolving DNS.

    `requests` would otherwise run its own `getaddrinfo` when opening the
    socket, leaving a TOCTOU window where a DNS answer could change between
    the check and the connection. Host header, TLS SNI and certificate
    hostname verification all stay tied to the original URL's hostname.
    """

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        pin = request.headers.pop(_PIN_HEADER, None)
        parsed = urlparse(request.url or "")
        host = parsed.hostname or ""
        if not pin:
            return super().get_connection_with_tls_context(
                request, verify, proxies=proxies, cert=cert
            )
        host_params, pool_kwargs = self.build_connection_pool_key_attributes(
            request, verify, cert
        )
        host_params["host"] = pin
        if host_params["scheme"] == "https":
            pool_kwargs = {
                **pool_kwargs,
                "server_hostname": host,
                "assert_hostname": host,
            }
        conn = self.poolmanager.connection_from_host(
            **host_params, pool_kwargs=pool_kwargs
        )
        default_port = 443 if parsed.scheme == "https" else 80
        display_host = f"[{host}]" if ":" in host else host
        request.headers["Host"] = (
            display_host
            if parsed.port in (None, default_port)
            else f"{display_host}:{parsed.port}"
        )
        return conn


def _make_session() -> requests.Session:
    session = requests.Session()
    adapter = _PinnedHTTPAdapter()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


_SESSION = _make_session()



def fetch_bytes(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    deadline: float = DEFAULT_DEADLINE,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    session=None,
    response_headers: dict[str, str] | None = None,
) -> bytes:
    """Download *url* and return its body, or raise :class:`FetchError`.

    The initial URL and *every* redirect hop are validated: plain http(s) only,
    never a private/loopback/metadata address, and never an https -> http
    downgrade. Redirects are followed by hand for exactly that reason - once
    `requests` follows them itself, the hop it took is no longer visible.

    The body is streamed, so `max_bytes` (a larger response is refused as soon
    as it is exceeded) and `deadline` (seconds of wall clock for the whole
    transfer) are enforced rather than merely advertised. `timeout` bounds a
    single socket operation underneath.

    Pass *session* to fetch through an existing `requests` session (connection
    reuse); without one, a shared session pinned to the validated IPs (mounted
    with `_PinnedHTTPAdapter`) is used. If *response_headers* is given, the
    final response's headers are copied into it with lowercased names -
    `requests` hands back a `CaseInsensitiveDict`, but the copy is a plain
    `dict`, so callers must not depend on the wire casing. Look up
    `content-type`, not `Content-Type`.
    """
    client = _SESSION if session is None else session
    pinned = session is None and isinstance(client, requests.Session)

    end = time.monotonic() + deadline
    current = url
    for _hop in range(max_redirects + 1):
        ips = _validate(current)
        if time.monotonic() > end:
            raise FetchError(f"Fetching {current} exceeded {deadline}s", kind=DEADLINE)
        headers = {"User-Agent": USER_AGENT}
        if pinned and ips:
            headers[_PIN_HEADER] = ips[0]
        try:
            res = client.get(
                current,
                headers=headers,
                timeout=(timeout, timeout),
                stream=True,
                allow_redirects=False,
            )
        except Exception as error:
            raise FetchError(f"Couldn't retrieve {current}: {error}") from error

        try:
            location = _redirect_target(res, current, max_redirects)
            if location is not None:
                current = location
                continue
            try:
                res.raise_for_status()
            except Exception as error:
                raise FetchError(f"Couldn't retrieve {current}: {error}") from error
            if response_headers is not None:
                # `res.headers` is case-insensitive, but this target is a plain
                # dict: normalise the names, or a caller's `headers["content-type"]`
                # silently misses the wire casing (`Content-Type`) and reads "".
                response_headers.update({k.lower(): v for k, v in res.headers.items()})
            return _read_body(res, current, max_bytes, end, deadline)
        finally:
            # Always release the connection, including on the early exits
            # above; iter_content() consumed the stream, so res.content is
            # unavailable afterwards.
            with contextlib.suppress(Exception):
                res.close()

    raise FetchError(f"Too many redirects retrieving {url}", kind=REDIRECTS)


def _validate(url: str) -> list[str]:
    """Validate a hop URL before I/O and return its validated IPs."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise FetchError(f"Unsupported URL scheme: {url}", kind=SCHEME)
    ips = _resolved_ips(parsed.hostname)
    if ips is None:
        # Unresolvable: let the connection fail on its own terms.
        return []
    if ips and all(not _is_internal_ip(ipaddress.ip_address(a)) for a in ips):
        return ips
    raise FetchError(f"Refusing to fetch internal address: {url}", kind=INTERNAL)



def _redirect_target(res, current: str, max_redirects: int) -> str | None:
    """Return the validated next hop, or None when *res* is a final response."""
    if not (res.is_redirect or res.is_permanent_redirect):
        return None
    next_url = urljoin(current, res.headers.get("location", ""))
    if urlparse(current).scheme == "https" and urlparse(next_url).scheme == "http":
        raise FetchError(
            f"Redirect downgraded https to http, blocked: {current} -> {next_url}",
            kind=DOWNGRADE,
        )
    return next_url


def _read_body(res, url: str, max_bytes: int, end: float, deadline: float) -> bytes:
    """Stream the response body, bounded in size and in wall-clock time."""
    length = res.headers.get("content-length")
    if length:
        try:
            if int(str(length).strip()) > max_bytes:
                raise FetchError(f"Response too large: {url}", kind=SIZE)
        except ValueError:
            # Malformed content-length: the streaming cap below still bounds
            # the download.
            pass

    body = bytearray()
    for chunk in res.iter_content(chunk_size=CHUNK_SIZE):
        if not chunk:
            continue
        body.extend(chunk)
        if len(body) > max_bytes:
            raise FetchError(f"Response too large: {url}", kind=SIZE)
        if time.monotonic() > end:
            raise FetchError(f"Fetching {url} exceeded {deadline}s", kind=DEADLINE)
    return bytes(body)
