"""受控出站传输层：DNS 解析校验、底层连接 IP 钉住、重定向逐跳检查与大小/类型截断。"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import getproxies

import requests
import urllib3.util.connection as _urllib3_conn

_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset=[\"']?\s*([A-Za-z0-9._-]+)", re.I)


def _detect_text_encoding(resp: Any, raw_bytes: bytes) -> str:
    """在不触发 requests 响应流二次消费的前提下解析文本编码（忽略未在 Header 显式声明时的 ISO-8859-1 默认值）。"""
    declared = (getattr(resp, "encoding", None) or "").strip()
    headers = getattr(resp, "headers", None) or {}
    ctype = ""
    if hasattr(headers, "items"):
        for hk, hv in headers.items():
            if str(hk).lower() == "content-type":
                ctype = str(hv or "")
                break
    has_explicit_charset = "charset=" in ctype.lower()
    if declared and (has_explicit_charset or declared.lower() not in ("iso-8859-1", "latin-1", "latin1")):
        return declared
    meta = _META_CHARSET_RE.search(raw_bytes[:4096])
    if meta:
        try:
            return meta.group(1).decode("ascii", errors="ignore").strip() or "utf-8"
        except Exception:
            pass
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(raw_bytes[:65536]).best()
        if best and best.encoding:
            return str(best.encoding)
    except Exception:
        pass
    return "utf-8"

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa", ".corp")
_CLASH_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
_LOOPBACK_PROXY_HOSTS = {"127.0.0.1", "localhost", "::1"}

_PINNED_TLS = threading.local()
_HOOK_LOCK = threading.Lock()
_ORIG_CREATE_CONNECTION = _urllib3_conn.create_connection
_HOOK_INSTALLED = False


def _is_clash_fake_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return ip_obj.version == 4 and ip_obj in _CLASH_FAKE_IP_NET


def _trusted_loopback_proxy_addresses() -> List[Tuple[str, int]]:
    """收集当前进程显式配置的本地回环代理主机与端口。"""
    urls: List[str] = []
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        val = (os.environ.get(key) or "").strip()
        if val:
            urls.append(val)
    if not urls:
        for val in (getproxies() or {}).values():
            if val:
                urls.append(str(val).strip())

    out: List[Tuple[str, int]] = []
    for raw in urls:
        try:
            parts = urlsplit(raw if "://" in raw else f"http://{raw}")
        except ValueError:
            continue
        host = (parts.hostname or "").strip().lower().rstrip(".")
        if host in _LOOPBACK_PROXY_HOSTS and parts.port:
            out.append((host, int(parts.port)))
    return out


def allow_local_clash_fake_ip() -> bool:
    """仅在非 CI 本地环境且存在受信本地回环代理（或显式开启开关）时放行 Clash TUN Fake-IP。"""
    if os.environ.get("GITHUB_ACTIONS", "").lower() == "true" or os.environ.get("CI", "").lower() == "true":
        return False
    override = (os.environ.get("DAILYPAPER_ALLOW_FAKE_IP") or "").strip()
    if override == "0":
        return False
    if override == "1":
        return True
    return bool(_trusted_loopback_proxy_addresses())


def _check_resolved_ip(addr_str: str, host: str, *, allow_fake_ip: bool) -> None:
    ip_obj = ipaddress.ip_address(addr_str)
    if allow_fake_ip and _is_clash_fake_ip(ip_obj):
        return
    if (
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise ValueError(f"disallowed resolved IP {addr_str} for {host}")


def validate_and_resolve_public_url(
    url: str,
    *,
    allow_fake_ip: Optional[bool] = None,
    getaddrinfo_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[str, str, int, List[Tuple]]:
    """校验出站 URL 并将主机解析到已校验的公网地址列表。"""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("empty url")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"disallowed scheme: {parts.scheme!r}")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("missing hostname")
    if host == "localhost" or any(host.endswith(suf) for suf in _BLOCKED_HOST_SUFFIXES):
        raise ValueError(f"disallowed internal hostname: {host}")

    port = parts.port or (443 if parts.scheme == "https" else 80)

    # 1. 字面 IP：严禁任何非公网地址及字面 198.18.0.0/15
    try:
        lit_ip = ipaddress.ip_address(host)
    except ValueError:
        lit_ip = None

    if lit_ip is not None:
        if (
            not lit_ip.is_global
            or lit_ip.is_private
            or lit_ip.is_loopback
            or lit_ip.is_link_local
            or lit_ip.is_reserved
            or lit_ip.is_multicast
            or lit_ip.is_unspecified
            or _is_clash_fake_ip(lit_ip)
        ):
            raise ValueError(f"disallowed non-public IP literal: {host}")
        af = socket.AF_INET6 if lit_ip.version == 6 else socket.AF_INET
        sa = (host, port, 0, 0) if lit_ip.version == 6 else (host, port)
        return raw, host, port, [(af, socket.SOCK_STREAM, 0, "", sa)]

    # 2. 域名：禁止无点号单标签内网名，解析并固定到已校验公网 IP 列表
    if "." not in host:
        raise ValueError(f"disallowed single-label hostname: {host}")

    resolver = getaddrinfo_fn or socket.getaddrinfo
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"DNS resolution failed for {host}: {exc}") from exc
    if not infos:
        raise ValueError(f"no DNS records for {host}")

    use_fake_ip = allow_local_clash_fake_ip() if allow_fake_ip is None else bool(allow_fake_ip)
    validated_infos: List[Tuple] = []
    for info in infos:
        sa = info[4]
        addr_str = str(sa[0]).split("%", 1)[0]
        _check_resolved_ip(addr_str, host, allow_fake_ip=use_fake_ip)
        validated_infos.append(tuple(info))
    return raw, host, port, validated_infos


def _connect_pinned_sockaddrs(
    infos: List[Tuple],
    timeout: Any,
    source_address: Optional[Tuple[str, int]],
    socket_options: Any,
) -> socket.socket:
    err: Optional[OSError] = None
    for af, socktype, proto, _canon, sa in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if socket_options:
                _urllib3_conn._set_socket_options(sock, socket_options)
            if timeout is not _urllib3_conn._DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            err = exc
            if sock is not None:
                sock.close()
    if err is not None:
        raise err
    raise OSError("no validated socket addresses available")


def _pinned_create_connection(
    address: Tuple[str, int],
    timeout: Any = _urllib3_conn._DEFAULT_TIMEOUT,
    source_address: Optional[Tuple[str, int]] = None,
    socket_options: Any = None,
) -> socket.socket:
    pin = getattr(_PINNED_TLS, "active", None)
    if not pin:
        return _ORIG_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address, socket_options=socket_options)

    host_req = str(address[0]).strip("[]").lower().rstrip(".")
    port_req = int(address[1])
    if (host_req, port_req) in pin["proxy_addrs"]:
        return _ORIG_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address, socket_options=socket_options)
    if host_req == pin["host"] and port_req == pin["port"]:
        return _connect_pinned_sockaddrs(pin["infos"], timeout, source_address, socket_options)
    raise ValueError(f"Blocked unpinned outbound connection to {address!r}")


def _ensure_pinned_connection_hook() -> None:
    global _HOOK_INSTALLED
    if _HOOK_INSTALLED:
        return
    with _HOOK_LOCK:
        if not _HOOK_INSTALLED:
            _urllib3_conn.create_connection = _pinned_create_connection
            _HOOK_INSTALLED = True


@contextmanager
def pinned_outbound_connection(
    host: str,
    port: int,
    validated_infos: List[Tuple],
    proxy_addrs: Optional[Iterable[Tuple[str, int]]] = None,
):
    """在上下文中强制 urllib3 仅连接预先校验过的解析地址，彻底杜绝 DNS 重绑定。"""
    _ensure_pinned_connection_hook()
    prev = getattr(_PINNED_TLS, "active", None)
    _PINNED_TLS.active = {
        "host": host,
        "port": int(port),
        "infos": list(validated_infos),
        "proxy_addrs": set(proxy_addrs or _trusted_loopback_proxy_addresses()),
    }
    try:
        yield
    finally:
        _PINNED_TLS.active = prev


def _read_bounded_bytes(resp: Any, max_bytes: int, deadline: float) -> Optional[bytes]:
    chunks: List[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=16384):
        if time.monotonic() > deadline:
            return None
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _host_matches_allowed_domains(host: str, allowed_domains: Iterable[str]) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    for dom in allowed_domains:
        d = str(dom or "").strip().lower().lstrip(".").rstrip(".")
        if d and (h == d or h.endswith("." + d)):
            return True
    return False


def safe_fetch_outbound_response(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 20.0,
    max_redirects: int = 5,
    allowed_domains: Optional[Iterable[str]] = None,
    allowed_content_types: Optional[Tuple[str, ...]] = None,
    require_pdf_magic: bool = False,
    headers: Optional[Dict[str, str]] = None,
    http_get: Optional[Callable[..., Any]] = None,
    getaddrinfo_fn: Optional[Callable[..., Any]] = None,
    before_request: Optional[Callable[[], None]] = None,
) -> Optional[Tuple[bytes, str, str]]:
    """逐跳校验 + 逐跳域名白名单 + DNS IP 钉住 + 体积/类型/PDF 魔数校验的安全 HTTP GET，返回 (bytes, encoding, final_url) 或 None。"""
    getter = http_get or requests.get
    req_headers = dict(headers or {})
    allowed_list = list(allowed_domains) if allowed_domains is not None else None
    deadline = time.monotonic() + float(timeout)
    current_url, host, port, infos = validate_and_resolve_public_url(url, getaddrinfo_fn=getaddrinfo_fn)
    if allowed_list is not None and not _host_matches_allowed_domains(host, allowed_list):
        raise ValueError(f"disallowed host {host} outside allowed_domains")
    proxy_addrs = _trusted_loopback_proxy_addresses()

    for _hop in range(max_redirects + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            raise TimeoutError("outbound fetch wall-clock budget exceeded")
        if before_request is not None:
            before_request()
        with pinned_outbound_connection(host, port, infos, proxy_addrs):
            resp = getter(
                current_url,
                timeout=min(remaining, 15.0),
                headers=req_headers,
                allow_redirects=False,
                stream=True,
            )
        try:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("Location") or "").strip()
                if not loc:
                    return None
                next_url = urljoin(current_url, loc)
                current_url, host, port, infos = validate_and_resolve_public_url(
                    next_url, getaddrinfo_fn=getaddrinfo_fn
                )
                if allowed_list is not None and not _host_matches_allowed_domains(host, allowed_list):
                    raise ValueError(f"disallowed redirect host {host} outside allowed_domains")
                continue
            if resp.status_code != 200:
                return None

            ctype = (resp.headers.get("Content-Type") or "").lower()
            if require_pdf_magic:
                if ctype and any(bad in ctype for bad in ("text/html", "application/xhtml", "application/json", "text/plain")):
                    return None
            elif allowed_content_types and ctype:
                if not any(tok in ctype for tok in allowed_content_types):
                    return None

            clen = resp.headers.get("Content-Length")
            if clen and str(clen).strip().isdigit() and int(str(clen).strip()) > max_bytes:
                return None

            raw_bytes = _read_bounded_bytes(resp, max_bytes=max_bytes, deadline=deadline)
            if raw_bytes is None:
                return None
            if require_pdf_magic:
                if b"%PDF-" not in raw_bytes[:1024]:
                    return None
                return raw_bytes, "binary", current_url

            enc = _detect_text_encoding(resp, raw_bytes)
            return raw_bytes, enc, current_url
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()

    return None


_SENSITIVE_PUBLIC_QUERY_KEYS = frozenset({
    "token", "auth", "sig", "signature", "ticket", "session", "sessionid",
    "jsessionid", "sid", "cookie", "key", "apikey", "api_key", "access_token",
    "expires", "exp", "policy", "credential", "klogin", "uid", "uniplatform",
    "md5", "pid", "hash", "hmac", "nonce", "awsaccesskeyid",
})
_EPHEMERAL_PDF_HOSTS = ("pdf.sciencedirectassets.com", "ars.els-cdn.com")


def _is_institutional_proxy_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if not h:
        return False
    if any(tok in h for tok in ("webvpn", "ezproxy", "libproxy", "proxy.lib")):
        return True
    return h.startswith("vpn.") or ".vpn." in h


def sanitize_public_url(url: str, *, is_pdf: bool = False) -> str:
    """Strip session/token/proxy/temporary signature parameters before saving URLs to public archives."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    if parts.username or parts.password:
        return ""
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or any(host.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        return ""
    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            not ip_obj.is_global
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return ""
    except ValueError:
        pass

    if _is_institutional_proxy_host(host):
        return ""

    had_jsession = ";jsessionid" in (parts.path or "").lower()
    clean_path = re.sub(r";jsessionid=[^/?#]*", "", parts.path or "", flags=re.I)

    kept_params = []
    stripped_sensitive = had_jsession
    low_url = raw.lower()
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        kl = k.strip().lower()
        is_cnki_signed_v = (
            kl == "v"
            and len(v.strip()) >= 12
            and ("cnki.net" in host or "/download" in low_url or "/kcms" in low_url)
        )
        if (
            kl in _SENSITIVE_PUBLIC_QUERY_KEYS
            or kl.startswith(("x-amz-", "amz-"))
            or is_cnki_signed_v
        ):
            stripped_sensitive = True
            continue
        kept_params.append((k, v))

    if is_pdf and stripped_sensitive:
        return ""
    if is_pdf and any(host == eh or host.endswith("." + eh) for eh in _EPHEMERAL_PDF_HOSTS):
        return ""

    clean_query = urlencode(kept_params, doseq=True)
    return urlunsplit((parts.scheme.lower(), parts.netloc, clean_path, clean_query, ""))
