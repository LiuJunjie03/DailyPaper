#!/usr/bin/env python3
"""Push CNKI paper data to Zotero via local Connector API (localhost:23119).

Session strategy: deterministic sessionID derived from content hash.
- 201 = saved successfully
- 409 = SESSION_EXISTS = already saved (idempotent, treat as success)
- Zotero's session gc/remove are buggy, sessions persist until restart.
  Deterministic IDs turn this bug into a feature: same content → same ID → 409 = already done.
"""

import argparse
import hashlib
import http.client
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

if getattr(sys.stdout, 'buffer', None) is not None and (getattr(sys.stdout, 'encoding', '') or '').lower() != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
if getattr(sys.stderr, 'buffer', None) is not None and (getattr(sys.stderr, 'encoding', '') or '').lower() != 'utf-8':
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

ZOTERO_API = 'http://127.0.0.1:23119/connector'
HTTP_TIMEOUT = 15  # seconds, matching Zotero Connector extension
MAX_PDF_BYTES = 50 * 1024 * 1024
DEFAULT_CNKI_COOKIE_DOMAINS = ('cnki.net', 'cnki.com.cn')
DEFAULT_ATTACHMENT_STATE_FILE = os.path.join(tempfile.gettempdir(), 'dailypaper_zotero_attachments.json')
_BLOCKED_HOST_SUFFIXES = ('.localhost', '.local', '.internal', '.lan', '.home', '.arpa', '.corp')


def zotero_request(endpoint, data=None, timeout=HTTP_TIMEOUT):
    """Send request to Zotero local API with timeout."""
    url = f'{ZOTERO_API}/{endpoint}'
    body = json.dumps(data or {}, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={
        'Content-Type': 'application/json',
        'X-Zotero-Connector-API-Version': '3'
    })
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        text = resp.read().decode('utf-8')
        return resp.status, json.loads(text) if text else None
    except urllib.error.HTTPError as e:
        resp_body = e.read().decode('utf-8', errors='replace')
        try:
            return e.code, json.loads(resp_body) if resp_body else None
        except json.JSONDecodeError:
            return e.code, {'error': resp_body}
    except urllib.error.URLError:
        return 0, None
    except TimeoutError:
        return -1, {'error': f'请求超时 ({timeout}s)'}


_VOLATILE_URL_QUERY_KEYS = frozenset({
    'fbclid', 'gclid', 'jsessionid', 'phpsessid', 'sessionid', 'session',
    'x-amz-signature', 'x-amz-credential', 'x-amz-date',
    'x-amz-expires', 'x-amz-security-token',
    'access_token', 'id_token', 'auth_token', 'token', 'ticket',
    'auth', 'sig', 'signature', 'expires', 'exp',
})
LEDGER_NAMESPACE = 'zotero'


def _clean_doi_token(raw):
    text = str(raw or '').strip().lower()
    if not text:
        return ''
    text = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', text)
    text = re.sub(r'^doi:\s*', '', text)
    while text and text[-1] in '.,; \t':
        text = text[:-1]
    while text.endswith(')') and text.count(')') > text.count('('):
        text = text[:-1].rstrip('.,; \t')
    while text.endswith(']') and text.count(']') > text.count('['):
        text = text[:-1].rstrip('.,; \t')
    if text.startswith('10.') and '/' in text:
        return text
    return ''


def _is_route_fragment(frag):
    f = str(frag or '').strip()
    if not f:
        return False
    return f.startswith(('/', '!')) or ('/' in f) or ('=' in f) or ('?' in f)


def _sanitize_route_fragment(frag, *, sort_query=False):
    if not _is_route_fragment(frag):
        return ''
    text = str(frag or '').strip()
    if '?' not in text:
        return text
    route_path, frag_query = text.split('?', 1)
    kept_query = []
    for k, v in parse_qsl(frag_query, keep_blank_values=False):
        kl = k.strip().lower()
        if kl in _VOLATILE_URL_QUERY_KEYS or kl.startswith('utm_'):
            continue
        kept_query.append((k, v))
    if sort_query:
        kept_query.sort()
    return f'{route_path}?{urlencode(kept_query)}' if kept_query else route_path


_ARTICLE_URL_QUERY_KEYS = frozenset({
    'filename', 'article_id', 'articleid', 'paper_id', 'paperid',
    'docid', 'pmid', 'pmcid', 'doi', 'pii',
})


def _is_article_level_source_url(raw_url):
    text = str(raw_url or '').strip()
    if not text:
        return False
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    scheme = (parts.scheme or '').lower()
    host = (parts.netloc or '').lower()
    if scheme not in ('http', 'https') or not host:
        return False
    path = (parts.path or '').lower()
    low_url = text.lower()
    q = {k.strip().lower(): v.strip() for k, v in parse_qsl(parts.query, keep_blank_values=False) if v.strip()}
    if q.get('dbcode') and q.get('dbname') and q.get('filename'):
        return True
    if 'cnki.net' in host and '/article/' in path and q.get('v'):
        return True
    if 'doi.org/10.' in low_url:
        return True
    if re.search(r'arxiv\.org/(?:abs|pdf|html)/(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})', low_url):
        return True
    if re.search(r'pubmed\.ncbi\.nlm\.nih\.gov/\d{5,}/?', low_url):
        return True
    if re.search(r'ncbi\.nlm\.nih\.gov/pmc/articles/pmc\d+', low_url):
        return True
    if re.search(r'sciencedirect\.com/science/article/pii/s[0-9a-z]+', low_url):
        return True
    if any(k in _ARTICLE_URL_QUERY_KEYS for k in q):
        return True
    return False


def _sanitize_shareable_url(raw_url):
    text = str(raw_url or '').strip()
    if not text:
        return ''
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if not parts.scheme or not parts.netloc:
        return text
    kept_query = []
    for k, v in parse_qsl(parts.query, keep_blank_values=False):
        kl = k.strip().lower()
        if kl in _VOLATILE_URL_QUERY_KEYS or kl.startswith('utm_'):
            continue
        kept_query.append((k, v))
    kept_frag = _sanitize_route_fragment(parts.fragment, sort_query=False)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or '', urlencode(kept_query), kept_frag))


def _canonical_source_url(raw_url):
    text = str(raw_url or '').strip()
    if not text:
        return ''
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    scheme = (parts.scheme or '').lower()
    netloc = (parts.netloc or '').lower()
    if not scheme or not netloc:
        return text
    kept_query = []
    for k, v in parse_qsl(parts.query, keep_blank_values=False):
        kl = k.strip().lower()
        if kl in _VOLATILE_URL_QUERY_KEYS or kl.startswith('utm_'):
            continue
        kept_query.append((k, v))
    kept_query.sort()
    kept_frag = _sanitize_route_fragment(parts.fragment, sort_query=True)
    return urlunsplit((scheme, netloc, parts.path or '', urlencode(kept_query), kept_frag))


def _extract_stable_doi(item):
    direct = _clean_doi_token(item.get('DOI'))
    if direct:
        return direct
    for line in str(item.get('extra') or '').splitlines():
        m = re.match(r'^\s*doi\s*:\s*(\S+)', line, re.I)
        if m:
            cleaned = _clean_doi_token(m.group(1))
            if cleaned:
                return cleaned
    return ''


def _extract_stable_external_id(item):
    extra_text = str(item.get('extra') or '')
    for line in extra_text.splitlines():
        m_pmid = re.match(r'^\s*pmid\s*:\s*(\d+)', line, re.I)
        if m_pmid:
            return f"pmid:{m_pmid.group(1)}"
        m_pmc = re.match(r'^\s*pmcid\s*:\s*(pmc\d+)', line, re.I)
        if m_pmc:
            return f"pmcid:{m_pmc.group(1).lower()}"
    for raw in (item.get('archiveID'), extra_text, item.get('url')):
        text = str(raw or '').strip()
        if not text:
            continue
        m_arx = re.search(
            r'(?:arxiv[:/\s]+|arxiv\.org/(?:abs|pdf|html|e-print)/)(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})(?:v\d+)?',
            text,
            re.I,
        )
        if m_arx:
            return f"arxiv:{m_arx.group(1).lower()}"
        if raw is item.get('archiveID'):
            m_plain = re.fullmatch(r'(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})(?:v\d+)?', text, re.I)
            if m_plain:
                return f"arxiv:{m_plain.group(1).lower()}"
    return ''


def _norm_ws(val):
    return re.sub(r'\s+', ' ', str(val or '').strip()).lower()


def _item_content_signature(item):
    """Build a stable bibliographic identity independent of mutable fields (abstractNote, pages, extra)."""
    doi = _extract_stable_doi(item)
    if doi:
        return f'doi:{doi}'
    ext_id = _extract_stable_external_id(item)
    if ext_id:
        return ext_id

    creators = item.get('creators') or []
    creator_parts = []
    if isinstance(creators, list):
        for c in creators:
            if isinstance(c, dict):
                creator_parts.append(
                    f"{_norm_ws(c.get('creatorType'))}:"
                    f"{_norm_ws(c.get('name'))}:"
                    f"{_norm_ws(c.get('lastName'))}:"
                    f"{_norm_ws(c.get('firstName'))}"
                )
            elif c:
                creator_parts.append(_norm_ws(c))
    norm_title = _norm_ws(item.get('title'))
    norm_venue = _norm_ws(item.get('publicationTitle'))
    norm_date = _norm_ws(item.get('date'))
    norm_url = _canonical_source_url(item.get('url'))
    return '|'.join(['bib', norm_title, ';'.join(creator_parts), norm_venue, norm_date, norm_url])


def make_session_id(items):
    """Generate deterministic sessionID from sorted item signatures."""
    key = '\n'.join(sorted(_item_content_signature(item) for item in items))
    return hashlib.md5(key.encode('utf-8', errors='surrogateescape')).hexdigest()[:12]


def make_item_id(session_id, item, occurrence=0):
    """Generate order-independent per-item ID bound to content signature (never list position)."""
    sig = f"{_item_content_signature(item)}|{int(occurrence)}"
    digest = hashlib.sha256(sig.encode('utf-8', errors='surrogateescape')).hexdigest()[:12]
    return f'zot_{session_id}_{digest}'


def _make_ledger_key(session_id, item_id):
    return f'{LEDGER_NAMESPACE}|{session_id}|{item_id}'


def get_selected_collection():
    """Get currently selected Zotero collection."""
    status, data = zotero_request('getSelectedCollection')
    if status != 200 or not data:
        return None
    return data


def list_collections():
    """List all available Zotero collections."""
    data = get_selected_collection()
    if not data:
        print('Error: 无法连接 Zotero。请确保 Zotero 桌面端已启动。')
        return
    print(f'当前选中分类: {data.get("name", "?")} (ID: {data.get("id", "?")})')
    print(f'文库: {data.get("libraryName", "?")}')
    print()
    print('可用分类:')
    for t in data.get('targets', []):
        indent = '  ' * t.get('level', 0)
        recent = ' *' if t.get('recent') else ''
        print(f'  {indent}{t["name"]} (ID: {t["id"]}){recent}')


def parse_elearning(text):
    """Parse CNKI ELEARNING export format into structured fields."""
    text = text.replace('<br>', '\n').replace('\r', '')
    text = re.sub(r'<[^>]+>', '', text)  # strip HTML tags

    def get(key):
        m = re.search(rf'{re.escape(key)}:\s*(.+?)(?=\n|$)', text)
        return m.group(1).strip() if m else ''

    return {
        'title': get('Title-题名'),
        'authors': [a.strip() for a in get('Author-作者').split(';') if a.strip()],
        'journal': get('Source-刊名'),
        'year': get('Year-年'),
        'pubTime': get('PubTime-出版时间'),
        'keywords': [k.strip() for k in get('Keyword-关键词').split(';') if k.strip()],
        'abstract': get('Summary-摘要'),
        'volume': get('Roll-卷'),
        'issue': get('Period-期'),
        'pageCount': get('PageCount-页数'),
        'pages': get('Page-页码'),
        'organs': get('Organ-机构'),
        'link': get('Link-链接'),
        'doi': get('DOI-DOI') or get('DOI'),
        'srcDb': get('SrcDatabase-来源库'),
    }


def build_zotero_item(paper):
    """Build Zotero item JSON from paper data (matching Zotero Connector output)."""
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    raw_authors = paper.get('authors')
    creators = []
    if isinstance(raw_authors, list):
        for a in raw_authors:
            if isinstance(a, dict):
                creators.append(dict(a))
            elif str(a or '').strip():
                creators.append({'name': str(a).strip(), 'creatorType': 'author'})
    elif isinstance(raw_authors, str) and raw_authors.strip():
        for a in re.split(r'[;；]', raw_authors):
            if a.strip():
                creators.append({'name': a.strip(), 'creatorType': 'author'})

    item = {
        'itemType': 'journalArticle',
        'title': paper.get('title', ''),
        'abstractNote': paper.get('abstract', ''),
        'date': paper.get('pubTime') or paper.get('pubDate') or paper.get('year', ''),
        'language': 'zh-CN',
        'libraryCatalog': 'CNKI',
        'accessDate': now,
        'volume': paper.get('volume', ''),
        'pages': paper.get('pages', ''),
        'publicationTitle': paper.get('journal', ''),
        'issue': paper.get('issue', ''),
        'creators': creators,
        'tags': [{'tag': k, 'type': 1} for k in (paper.get('keywords') or [])],
        'attachments': [],
    }

    raw_doi = str(paper.get('doi') or paper.get('DOI') or '').strip()
    if raw_doi:
        cleaned_doi = _clean_doi_token(raw_doi)
        item['DOI'] = cleaned_doi or raw_doi

    # URL: use Zotero Connector's format for compatibility, falling back to pageUrl/url so raw inputs keep page identity
    dbcode = paper.get('dbcode', '')
    dbname = paper.get('dbname', '')
    filename = paper.get('filename', '')
    if dbcode and dbname and filename:
        item['url'] = f'https://kns.cnki.net/KCMS/detail/detail.aspx?dbcode={dbcode}&dbname={dbname}&filename={filename}'
    else:
        raw_url = str(paper.get('link') or paper.get('pageUrl') or paper.get('url') or '').strip()
        if raw_url:
            item['url'] = _sanitize_shareable_url(raw_url)

    # ISSN
    if paper.get('issn'):
        item['ISSN'] = paper['issn']

    # Build extra field (matching Zotero Connector's CNKI translator output)
    extra_parts = []
    if paper.get('journalEN'):
        extra_parts.append(f'original-container-title: {paper["journalEN"]}')
    if paper.get('foundation'):
        extra_parts.append(f'foundation: {paper["foundation"]}')
    if paper.get('downloadCount'):
        extra_parts.append(f'download: {paper["downloadCount"]}')
    if paper.get('album'):
        extra_parts.append(f'album: {paper["album"]}')
    if paper.get('clcCode'):
        extra_parts.append(f'CLC: {paper["clcCode"]}')
    if dbcode:
        extra_parts.append(f'dbcode: {dbcode}')
    if dbname:
        extra_parts.append(f'dbname: {dbname}')
    if filename:
        extra_parts.append(f'filename: {filename}')
    if paper.get('publicationTag'):
        extra_parts.append(f'publicationTag: {paper["publicationTag"]}')
    if paper.get('cif'):
        extra_parts.append(f'CIF: {paper["cif"]}')
    if paper.get('aif'):
        extra_parts.append(f'AIF: {paper["aif"]}')

    if extra_parts:
        item['extra'] = '\n'.join(extra_parts)

    return item


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _host_matches_domains(host, domains):
    h = (host or '').strip().lower().rstrip('.')
    if not h:
        return False
    for dom in domains or ():
        d = str(dom or '').strip().lower().lstrip('.').rstrip('.')
        if d and (h == d or h.endswith('.' + d)):
            return True
    return False


def _validate_and_resolve_public_http_url(url, *, getaddrinfo_fn=socket.getaddrinfo):
    raw = str(url or '').strip()
    if not raw:
        raise ValueError('empty pdf url')
    parts = urlsplit(raw)
    if parts.scheme not in ('http', 'https'):
        raise ValueError(f'disallowed url scheme: {parts.scheme!r}')
    if parts.username or parts.password:
        raise ValueError('url userinfo is not allowed')
    host = (parts.hostname or '').strip().lower().rstrip('.')
    if not host or host == 'localhost' or any(host.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        raise ValueError(f'disallowed host: {host!r}')
    port = parts.port or (443 if parts.scheme == 'https' else 80)

    def _check_ip(addr_str):
        ip_obj = ipaddress.ip_address(addr_str)
        if (
            not ip_obj.is_global
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f'disallowed resolved ip {addr_str} for {host}')

    try:
        _check_ip(host)
        ip_obj = ipaddress.ip_address(host)
        af = socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET
        sa = (host, port, 0, 0) if ip_obj.version == 6 else (host, port)
        validated_infos = [(af, socket.SOCK_STREAM, 0, '', sa)]
    except ValueError as exc:
        if 'disallowed resolved ip' in str(exc):
            raise
        if '.' not in host:
            raise ValueError(f'disallowed single-label host: {host!r}')
        infos = getaddrinfo_fn(host, port, type=socket.SOCK_STREAM)
        if not infos:
            raise ValueError(f'dns resolution failed for {host}')
        validated_infos = []
        for entry in infos:
            _check_ip(entry[4][0].split('%', 1)[0])
            validated_infos.append(tuple(entry))
    return raw, host, port, validated_infos


def _validate_public_http_url(url, *, getaddrinfo_fn=socket.getaddrinfo):
    raw, host, _port, _infos = _validate_and_resolve_public_http_url(url, getaddrinfo_fn=getaddrinfo_fn)
    return raw, host


def _trusted_loopback_proxies():
    addrs = set()
    for key in ('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY', 'https_proxy', 'http_proxy', 'all_proxy'):
        val = (os.environ.get(key) or '').strip()
        if not val:
            continue
        try:
            parts = urlsplit(val if '://' in val else f'http://{val}')
        except ValueError:
            continue
        phost = (parts.hostname or '').strip().lower().rstrip('.')
        if phost in ('127.0.0.1', 'localhost', '::1') and parts.port:
            addrs.add((phost, int(parts.port)))
    return addrs


def _connect_pinned_sockaddrs(validated_infos, timeout, source_address):
    err = None
    for af, socktype, proto, _canon, sa in validated_infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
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
    raise OSError('no validated socket addresses available')


def _build_pinned_opener(expected_host, expected_port, validated_infos):
    proxy_addrs = _trusted_loopback_proxies()

    class _PinnedHTTPConnection(http.client.HTTPConnection):
        def connect(self):
            req_host = str(self.host or '').strip('[]').lower().rstrip('.')
            req_port = int(self.port)
            if (req_host, req_port) in proxy_addrs:
                return super().connect()
            if req_host != expected_host or req_port != int(expected_port):
                raise ValueError(f'blocked unpinned outbound connection to {req_host}:{req_port}')
            self.sock = _connect_pinned_sockaddrs(validated_infos, self.timeout, self.source_address)
            if self._tunnel_host:
                self._tunnel()

    class _PinnedHTTPSConnection(http.client.HTTPSConnection):
        def connect(self):
            req_host = str(self.host or '').strip('[]').lower().rstrip('.')
            req_port = int(self.port)
            if (req_host, req_port) in proxy_addrs:
                return super().connect()
            if req_host != expected_host or req_port != int(expected_port):
                raise ValueError(f'blocked unpinned outbound connection to {req_host}:{req_port}')
            sock = _connect_pinned_sockaddrs(validated_infos, self.timeout, self.source_address)
            if self._tunnel_host:
                self.sock = sock
                self._tunnel()
                server_hostname = self._tunnel_host
            else:
                server_hostname = expected_host
            self.sock = self._context.wrap_socket(self.sock if self._tunnel_host else sock, server_hostname=server_hostname)

    class _PinnedHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_PinnedHTTPConnection, req)

    class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(_PinnedHTTPSConnection, req, context=self._context)

    ctx = ssl.create_default_context()
    return urllib.request.build_opener(_NoRedirectHandler(), _PinnedHTTPHandler(), _PinnedHTTPSHandler(context=ctx))


def download_pdf(
    pdf_url,
    cookies='',
    referer='https://kns.cnki.net',
    *,
    max_bytes=MAX_PDF_BYTES,
    allowed_cookie_domains=DEFAULT_CNKI_COOKIE_DOMAINS,
    max_redirects=5,
    getaddrinfo_fn=socket.getaddrinfo,
    opener=None,
):
    """Download PDF from verified CNKI host with DNS IP pinning, bounded streaming and strict cookie scoping."""
    try:
        current_url, host, port, validated_infos = _validate_and_resolve_public_http_url(
            pdf_url, getaddrinfo_fn=getaddrinfo_fn
        )
    except ValueError as exc:
        return None, f'不安全的 PDF 下载地址: {exc}'

    cookie_str = (cookies or '').strip()
    if cookie_str:
        if urlsplit(current_url).scheme.lower() != 'https':
            return None, f'拒绝通过明文 HTTP 发送知网 Cookie: {current_url}'
        if not _host_matches_domains(host, allowed_cookie_domains):
            return None, f'拒绝向非受信任知网域名发送 Cookie: {host}'

    for _hop in range(max_redirects + 1):
        http_opener = opener or _build_pinned_opener(host, port, validated_infos)
        cur_scheme = urlsplit(current_url).scheme.lower()
        req_headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0',
            'Accept': 'application/pdf,*/*',
        }
        if cookie_str and cur_scheme == 'https' and _host_matches_domains(host, allowed_cookie_domains):
            req_headers['Cookie'] = cookie_str
            req_headers['Referer'] = referer
        req = urllib.request.Request(current_url, headers=req_headers)
        try:
            resp = http_opener.open(req, timeout=60)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                loc = (exc.headers.get('Location') or '').strip() if exc.headers else ''
                exc.close()
                if not loc:
                    return None, f'HTTP {exc.code} 重定向缺少 Location'
                try:
                    current_url, host, port, validated_infos = _validate_and_resolve_public_http_url(
                        urljoin(current_url, loc), getaddrinfo_fn=getaddrinfo_fn
                    )
                except ValueError as v_exc:
                    return None, f'重定向目标被安全拦截: {v_exc}'
                if urlsplit(current_url).scheme.lower() != 'https' or not _host_matches_domains(host, allowed_cookie_domains):
                    # Leaving CNKI HTTPS boundary: never send CNKI cookies or CNKI referer.
                    cookie_str = ''
                continue
            return None, f'HTTP {exc.code}'
        except Exception as e:
            return None, str(e)

        try:
            content_type = (resp.headers.get('Content-Type') or 'application/pdf').strip()
            ctype_low = content_type.lower()
            if ctype_low and any(bad in ctype_low for bad in ('text/html', 'application/xhtml', 'application/json', 'text/plain')):
                return None, f'非 PDF 响应类型: {content_type}'
            clen = resp.headers.get('Content-Length')
            if clen and str(clen).strip().isdigit() and int(str(clen).strip()) > max_bytes:
                return None, f'PDF 超过大小上限 ({clen} bytes > {max_bytes} bytes)'

            chunks = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None, f'PDF 响应体超过大小上限 ({max_bytes} bytes)'
                chunks.append(chunk)
            data = b''.join(chunks)
            if len(data) < 1024:
                return None, f'PDF 文件太小 ({len(data)} bytes)，可能需要登录'
            if b'%PDF-' not in data[:1024]:
                return None, f'响应内容非有效 PDF (Content-Type: {content_type})'
            return data, content_type
        finally:
            close_fn = getattr(resp, 'close', None)
            if callable(close_fn):
                close_fn()

    return None, 'PDF 重定向次数过多'


_THREAD_LOCK_GUARD = threading.Lock()
_THREAD_LOCKS = {}


@contextmanager
def _acquire_lock_file(lock_path, timeout=10.0):
    """Thread- and process-exclusive advisory lock backed by an OS lock file."""
    abs_lock_path = os.path.abspath(lock_path)
    with _THREAD_LOCK_GUARD:
        tlock = _THREAD_LOCKS.setdefault(abs_lock_path, threading.Lock())
    parent = os.path.dirname(abs_lock_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    deadline = time.monotonic() + float(timeout)
    t_acquired = tlock.acquire(timeout=max(0.05, float(timeout)))
    if not t_acquired:
        raise TimeoutError(f'Timed out acquiring thread lock {abs_lock_path}')
    fd = None
    locked = False
    try:
        fd = os.open(abs_lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        if os.name == 'nt':
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f'Timed out acquiring ledger lock {abs_lock_path}')
                    time.sleep(0.01)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f'Timed out acquiring ledger lock {abs_lock_path}')
                    time.sleep(0.01)
        yield
    finally:
        if locked and fd is not None:
            if os.name == 'nt':
                import msvcrt
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        if fd is not None:
            os.close(fd)
        tlock.release()


@contextmanager
def _ledger_lock(path, timeout=10.0):
    """Cross-process exclusive lock for atomic attachment ledger read-modify-write."""
    with _acquire_lock_file(f'{os.path.abspath(path)}.lock', timeout=timeout):
        yield


@contextmanager
def _session_lock(path, prefix, session_id, timeout=30.0):
    """Serialize saveItems + stale-ledger invalidation per session so concurrent retries never see old-generation receipts."""
    key_digest = hashlib.sha256(f'{prefix}|{session_id}'.encode('utf-8')).hexdigest()[:16]
    lock_path = f'{os.path.abspath(path)}.{key_digest}.session.lock'
    with _acquire_lock_file(lock_path, timeout=timeout):
        yield


@contextmanager
def _attachment_upload_lock(path, ledger_key, timeout=30.0):
    """Serialize duplicate check + Zotero attachment upload + ledger write per item."""
    key_digest = hashlib.sha256(str(ledger_key).encode('utf-8')).hexdigest()[:16]
    lock_path = f'{os.path.abspath(path)}.{key_digest}.upload.lock'
    with _acquire_lock_file(lock_path, timeout=timeout):
        yield


def _pdf_content_token(pdf_bytes):
    return 'sha256:' + hashlib.sha256(pdf_bytes).hexdigest()


def _normalize_ledger_urls(val):
    if isinstance(val, list):
        return [str(u) for u in val if str(u or '').strip()]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def _session_state_key(prefix, session_id):
    return f'__session__|{prefix}|{session_id}'


def _pending_upload_key(ledger_key):
    return f'__pending__|{ledger_key}'


def _unverified_receipt_key(ledger_key):
    return f'__unverified__|{ledger_key}'


def _canonicalize_legacy_item_id(item_id):
    text = str(item_id or '').strip()
    if text.startswith('cnki_') or text.startswith('pm_'):
        return 'zot_' + text.split('_', 1)[1]
    return text


def _legacy_parent_ids(item_id, preferred_prefixes=('cnki', 'pm')):
    text = str(item_id or '').strip()
    if not text.startswith('zot_'):
        return []
    suffix = text[4:]
    return [f'{pfx}_{suffix}' for pfx in preferred_prefixes]


def _item_matches_force_targets(item, idx, item_id, force_items):
    if not force_items:
        return False
    targets = {str(t or '').strip().lower() for t in force_items if str(t or '').strip()}
    if not targets:
        return False
    candidates = {
        str(idx),
        str(item_id or '').strip().lower(),
        *(alt.lower() for alt in _legacy_parent_ids(item_id, ('cnki', 'pm'))),
    }
    doi = _extract_stable_doi(item)
    if doi:
        candidates.add(doi.lower())
    return bool(targets & candidates)


def _get_session_state(path, prefix, session_id):
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        return str(ledger.get(_session_state_key(prefix, session_id)) or '')


def _set_session_state(path, prefix, session_id, state):
    key = _session_state_key(prefix, session_id)
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        if state:
            if ledger.get(key) != state:
                ledger[key] = state
                _save_attachment_ledger(path, ledger)
        elif key in ledger:
            del ledger[key]
            _save_attachment_ledger(path, ledger)


def _ledger_has_attachment(path, ledger_key, pdf_url):
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        return str(pdf_url or '') in _normalize_ledger_urls(ledger.get(ledger_key))


def _ledger_has_confirmed_receipt(path, session_id, item_id, content_token):
    cand_item_ids = [item_id, *_legacy_parent_ids(item_id, ('cnki', 'pm'))]
    cand_keys = [
        f'{pfx}|{session_id}|{iid}'
        for pfx in (LEDGER_NAMESPACE, 'cnki', 'gs')
        for iid in cand_item_ids
    ]
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        return any(str(content_token or '') in _normalize_ledger_urls(ledger.get(k)) for k in cand_keys)


def _ledger_has_unverified_receipt(path, ledger_key, content_token):
    key = _unverified_receipt_key(ledger_key)
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        return str(content_token or '') in _normalize_ledger_urls(ledger.get(key))


def _demote_session_receipts(path, prefix, session_id):
    """Demote every old confirmed receipt in `session_id` to per-item `__unverified__` entries atomically."""
    if not os.path.exists(path):
        return
    prefixes = {prefix, LEDGER_NAMESPACE, 'cnki', 'gs'}
    key_prefixes = tuple(f'{p}|{session_id}|' for p in prefixes)
    session_keys = {f'__session__|{p}|{session_id}' for p in prefixes}
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        updated = {}
        changed = False
        for k, v in ledger.items():
            sk = str(k)
            if sk in session_keys:
                changed = True
                continue
            if sk.startswith(key_prefixes):
                parts = sk.split('|', 2)
                if len(parts) == 3:
                    canon_iid = _canonicalize_legacy_item_id(parts[2])
                    unv_key = _unverified_receipt_key(_make_ledger_key(session_id, canon_iid))
                    merged = _normalize_ledger_urls(updated.get(unv_key))
                    for tok in _normalize_ledger_urls(v):
                        if tok not in merged:
                            merged.append(tok)
                    if merged:
                        updated[unv_key] = merged
                    changed = True
                    continue
            updated[k] = v
        if changed:
            _save_attachment_ledger(path, updated)


def _clear_session_ledger(path, prefix, session_id):
    if not os.path.exists(path):
        return
    prefixes = {prefix, LEDGER_NAMESPACE, 'cnki', 'gs'}
    key_prefixes = (
        tuple(f'{p}|{session_id}|' for p in prefixes)
        + tuple(f'__pending__|{p}|{session_id}|' for p in prefixes)
        + tuple(f'__unverified__|{p}|{session_id}|' for p in prefixes)
    )
    session_keys = {f'__session__|{p}|{session_id}' for p in prefixes}
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        filtered = {
            k: v for k, v in ledger.items()
            if k not in session_keys and not str(k).startswith(key_prefixes)
        }
        if len(filtered) != len(ledger):
            _save_attachment_ledger(path, filtered)


def _record_ledger_attachment(path, ledger_key, pdf_url):
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        urls = _normalize_ledger_urls(ledger.get(ledger_key))
        if pdf_url not in urls:
            urls.append(pdf_url)
        ledger[ledger_key] = urls
        _save_attachment_ledger(path, ledger)


def _commit_uploaded_attachment(path, ledger_key, content_token):
    """Atomically clear pending/unverified markers and record confirmed content hash in a single os.replace."""
    pend_key = _pending_upload_key(ledger_key)
    unv_key = _unverified_receipt_key(ledger_key)
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        for marker_key in (pend_key, unv_key):
            if marker_key in ledger:
                rem = [t for t in _normalize_ledger_urls(ledger.get(marker_key)) if t != content_token]
                if rem:
                    ledger[marker_key] = rem
                else:
                    del ledger[marker_key]
        urls = _normalize_ledger_urls(ledger.get(ledger_key))
        if content_token not in urls:
            urls.append(content_token)
        ledger[ledger_key] = urls
        _save_attachment_ledger(path, ledger)


def _ledger_has_pending_upload(path, ledger_key, content_token):
    key = _pending_upload_key(ledger_key)
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        return str(content_token or '') in _normalize_ledger_urls(ledger.get(key))


def _mark_pending_upload(path, ledger_key, content_token):
    key = _pending_upload_key(ledger_key)
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        tokens = _normalize_ledger_urls(ledger.get(key))
        if content_token not in tokens:
            tokens.append(content_token)
            ledger[key] = tokens
            _save_attachment_ledger(path, ledger)


def _clear_pending_upload(path, ledger_key, content_token):
    key = _pending_upload_key(ledger_key)
    with _ledger_lock(path):
        ledger = _load_attachment_ledger(path)
        if key not in ledger:
            return
        tokens = [t for t in _normalize_ledger_urls(ledger.get(key)) if t != content_token]
        if tokens:
            ledger[key] = tokens
        else:
            del ledger[key]
        _save_attachment_ledger(path, ledger)


def _session_registry_path(ledger_path):
    return f'{os.path.abspath(ledger_path)}.sessions.json'


@contextmanager
def _session_registry_lock(ledger_path, timeout=10.0):
    lock_path = f'{os.path.abspath(ledger_path)}.sessions.lock'
    with _acquire_lock_file(lock_path, timeout=timeout):
        yield


@contextmanager
def _item_create_locks(ledger_path, sig_keys, timeout=30.0):
    """Acquire sorted per-item creation locks to serialize overlapping concurrent saveItems batches."""
    abs_ledger = os.path.abspath(ledger_path)
    ordered = sorted({str(sk) for sk in sig_keys if sk})
    with ExitStack() as stack:
        for sk in ordered:
            digest = sk[4:20] if str(sk).startswith('sig:') else hashlib.sha256(str(sk).encode('utf-8')).hexdigest()[:16]
            stack.enter_context(_acquire_lock_file(f'{abs_ledger}.{digest}.item.lock', timeout=timeout))
        yield


def _session_registry_key(sig):
    return 'sig:' + hashlib.sha256(str(sig).encode('utf-8', errors='surrogateescape')).hexdigest()


def _load_session_registry(ledger_path):
    raw = _load_attachment_ledger(_session_registry_path(ledger_path))
    if not isinstance(raw, dict):
        return {'version': 2, 'parents': {}, 'sessions': {}}
    if raw.get('version') == 2 and isinstance(raw.get('parents'), dict):
        parents = {}
        for sk, entry in raw['parents'].items():
            if isinstance(entry, dict) and entry.get('session_id') and entry.get('item_id'):
                parents[str(sk)] = {'session_id': str(entry['session_id']), 'item_id': str(entry['item_id'])}
        sessions = {}
        raw_sessions = raw.get('sessions')
        if isinstance(raw_sessions, dict):
            for sid, members in raw_sessions.items():
                if isinstance(members, dict):
                    sessions[str(sid)] = {str(sk): str(iid) for sk, iid in members.items() if iid}
        else:
            for sk, entry in parents.items():
                sessions.setdefault(entry['session_id'], {})[sk] = entry['item_id']
        return {'version': 2, 'parents': parents, 'sessions': sessions}

    # Upgrade legacy v1 flat map without storing raw URLs/signatures
    parents = {}
    sessions = {}
    for sig, entry in raw.items():
        if isinstance(entry, dict) and entry.get('session_id') and entry.get('item_id'):
            sk = sig if str(sig).startswith('sig:') else _session_registry_key(sig)
            sid = str(entry['session_id'])
            iid = str(entry['item_id'])
            parents[sk] = {'session_id': sid, 'item_id': iid}
            sessions.setdefault(sid, {})[sk] = iid
    return {'version': 2, 'parents': parents, 'sessions': sessions}


def _save_session_registry(ledger_path, data):
    path = _session_registry_path(ledger_path)
    parents = data.get('parents') if isinstance(data, dict) else None
    sessions = data.get('sessions') if isinstance(data, dict) else None
    if not parents and not sessions:
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.zotero_sess_', suffix='.tmp', dir=parent or None)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _record_session_parents(ledger_path, session_id, items, item_sigs, sig_counts, *, fresh_session=False, allow_adopted_409=False):
    if not fresh_session and not allow_adopted_409:
        return
    with _session_registry_lock(ledger_path):
        reg = _load_session_registry(ledger_path)
        old_snap = json.dumps(reg, sort_keys=True)
        parents = reg['parents']
        sessions = reg['sessions']

        stale_keys = [
            k for k, v in parents.items()
            if isinstance(v, dict) and v.get('session_id') == session_id
        ]
        for k in stale_keys:
            del parents[k]

        new_members = {}
        for item, sig in zip(items, item_sigs):
            if sig_counts.get(sig, 0) != 1 or not item.get('id'):
                continue
            sk = _session_registry_key(sig)
            parents[sk] = {'session_id': session_id, 'item_id': item['id']}
            new_members[sk] = item['id']

        if new_members:
            sessions[session_id] = new_members
        elif session_id in sessions:
            del sessions[session_id]

        if json.dumps(reg, sort_keys=True) != old_snap:
            _save_session_registry(ledger_path, reg)


def _allocate_new_session_id(reg, items):
    base_sid = make_session_id(items)
    sessions_map = reg.get('sessions') or {}
    if base_sid not in sessions_map:
        return base_sid
    target_keys = {_session_registry_key(_item_content_signature(it)) for it in items}
    if set(sessions_map[base_sid].keys()) == target_keys:
        return base_sid
    salt = 2
    while True:
        cand = hashlib.md5(f'{base_sid}|salt:{salt}'.encode('utf-8')).hexdigest()[:12]
        if cand not in sessions_map or set(sessions_map[cand].keys()) == target_keys:
            return cand
        salt += 1


def _legacy_cnki_candidate_sessions(items):
    """Build legacy 1cd7b6a/1838584 CNKI session candidates when raw DOI/pageUrl was dropped."""
    if not items:
        return []
    per_item_variants = []
    for item in items:
        creators = item.get('creators') or []
        creator_parts = []
        if isinstance(creators, list):
            for c in creators:
                if isinstance(c, dict):
                    creator_parts.append(
                        f"{_norm_ws(c.get('creatorType'))}:"
                        f"{_norm_ws(c.get('name'))}:"
                        f"{_norm_ws(c.get('lastName'))}:"
                        f"{_norm_ws(c.get('firstName'))}"
                    )
                elif c:
                    creator_parts.append(_norm_ws(c))
        c_joined = ';'.join(creator_parts)
        norm_title = _norm_ws(item.get('title'))
        norm_venue = _norm_ws(item.get('publicationTitle'))
        norm_date = _norm_ws(item.get('date'))
        raw_url = str(item.get('url') or '').strip()
        canon_url = _canonical_source_url(raw_url)
        date_opts = [norm_date] if not norm_date else [norm_date, '']

        variants = []
        for nd in date_opts:
            parts = ['bib', norm_title, c_joined, norm_venue, nd]
            if not creator_parts and not norm_venue and not nd:
                for u in (raw_url, ''):
                    sig_1cd7 = '|'.join(parts + [u])
                    has_url = _is_article_level_source_url(u)
                    variants.append(('cnki', 'cnki', sig_1cd7, has_url))
            else:
                variants.append(('cnki', 'cnki', '|'.join(parts), False))
        for nd in date_opts:
            for u in (canon_url, ''):
                sig_1838 = '|'.join(['bib', norm_title, c_joined, norm_venue, nd, u])
                has_url = _is_article_level_source_url(u)
                variants.append(('zotero', 'zot', sig_1838, has_url))
        per_item_variants.append(variants)

    by_pair = {}
    order = []
    variant_count = len(per_item_variants[0])
    if all(len(v) == variant_count for v in per_item_variants):
        for vi in range(variant_count):
            prefix, item_prefix, _, _ = per_item_variants[0][vi]
            sigs = [v[vi][2] for v in per_item_variants]
            verified_source = all(v[vi][3] for v in per_item_variants)
            key = '\n'.join(sorted(sigs))
            old_sid = hashlib.md5(key.encode('utf-8', errors='surrogateescape')).hexdigest()[:12]
            occ_counts = {}
            old_item_ids = []
            for sig in sigs:
                occ = occ_counts.get(sig, 0)
                occ_counts[sig] = occ + 1
                digest = hashlib.sha256(f'{sig}|{int(occ)}'.encode('utf-8', errors='surrogateescape')).hexdigest()[:12]
                old_item_ids.append(f'{item_prefix}_{old_sid}_{digest}')
            cand = (prefix, item_prefix, old_sid, old_item_ids, verified_source)
            pair = (prefix, old_sid)
            if pair not in by_pair:
                by_pair[pair] = cand
                order.append(pair)
            elif verified_source and not by_pair[pair][4]:
                by_pair[pair] = cand
    return [by_pair[p] for p in order]


def _has_local_session_evidence(ledger_path, prefix, session_id):
    key_digest = hashlib.sha256(f'{prefix}|{session_id}'.encode('utf-8')).hexdigest()[:16]
    lock_path = f'{os.path.abspath(ledger_path)}.{key_digest}.session.lock'
    if os.path.exists(lock_path):
        return True
    if not os.path.exists(ledger_path):
        return False
    ledger = _load_attachment_ledger(ledger_path)
    prefixes = {prefix, LEDGER_NAMESPACE, 'cnki', 'gs'}
    key_prefixes = (
        tuple(f'{p}|{session_id}|' for p in prefixes)
        + tuple(f'__pending__|{p}|{session_id}|' for p in prefixes)
        + tuple(f'__unverified__|{p}|{session_id}|' for p in prefixes)
    )
    session_keys = {f'__session__|{p}|{session_id}' for p in prefixes}
    return any(str(k) in session_keys or str(k).startswith(key_prefixes) for k in ledger)


def _resolve_legacy_session_for_new_items(
    ledger_path,
    reg,
    new_items,
    default_new_sid,
    *,
    adopt_legacy_session=None,
    ignore_legacy_session=False,
):
    if ignore_legacy_session or not new_items:
        return 'none', default_new_sid, None, None
    claimed_sessions = reg.get('sessions') or {}
    local_candidates = []
    for cand in _legacy_cnki_candidate_sessions(new_items):
        prefix, _item_prefix, old_sid, old_item_ids, verified_source = cand
        if old_sid == default_new_sid or old_sid in claimed_sessions:
            continue
        if _has_local_session_evidence(ledger_path, prefix, old_sid):
            local_candidates.append(cand)
    if not local_candidates:
        return 'none', default_new_sid, None, None

    if adopt_legacy_session:
        want = None if adopt_legacy_session in (True, 'auto', '*') else str(adopt_legacy_session).strip()
        for _prefix, _item_prefix, old_sid, old_item_ids, _verified in local_candidates:
            if want is None or old_sid == want:
                return 'adopt', old_sid, old_item_ids, old_sid

    for _prefix, _item_prefix, old_sid, old_item_ids, verified_source in local_candidates:
        if verified_source:
            return 'adopt', old_sid, old_item_ids, old_sid

    return 'pending', default_new_sid, None, local_candidates[0][2]


def _resolve_attachment_state_file(state_file=None):
    return str(state_file) if state_file else (os.environ.get('ZOTERO_ATTACHMENT_STATE_FILE') or DEFAULT_ATTACHMENT_STATE_FILE)


def _load_attachment_ledger(path):
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_attachment_ledger(path, data):
    if not data:
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.zotero_att_', suffix='.tmp', dir=parent or None)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def save_attachment(session_id, item_id, pdf_bytes, pdf_url, content_type='application/pdf', title='Full Text PDF'):
    """Upload PDF binary to Zotero via /connector/saveAttachment (Zotero 7.x workflow)."""
    metadata = json.dumps({
        'id': item_id + '_pdf',
        'parentItemID': item_id,
        'title': title,
        'url': _sanitize_shareable_url(pdf_url),
        'contentType': content_type,
    })
    url = f'{ZOTERO_API}/saveAttachment?sessionID={session_id}'
    req = urllib.request.Request(url, data=pdf_bytes, headers={
        'Content-Type': content_type,
        'X-Metadata': metadata,
        'Content-Length': str(len(pdf_bytes)),
        'X-Zotero-Connector-API-Version': '3',
    })
    try:
        resp = urllib.request.urlopen(req, timeout=60)
        body = resp.read().decode('utf-8', errors='replace')
        return resp.status, body or None
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', errors='replace')
    except Exception as e:
        return 0, str(e)


def save_items(
    items,
    uri='',
    attachments=None,
    cookies='',
    *,
    state_file=None,
    force_attachments=False,
    force_items=None,
    adopt_legacy_session=None,
    ignore_legacy_session=False,
    source_indices=None,
):
    """Push items to Zotero via saveItems API, optionally with PDF attachments.

    Uses deterministic sessionID (content hash) for idempotency:
    - 201 = saved successfully
    - 409 = same items already saved in this Zotero session (success)

    If attachments are provided, downloads and uploads PDFs after saving metadata.
    attachments format: [{"itemIndex": 0, "pdfUrl": "https://...", "title": "Full Text PDF", "cookies": "..."}, ...]
    """
    for item in items:
        if isinstance(item, dict) and item.get('url'):
            item['url'] = _sanitize_shareable_url(item['url'])

    raw_explicit_ids = [str(item.get('id') or '').strip() for item in items]
    explicit_id_counts = {}
    for eid in raw_explicit_ids:
        if eid:
            explicit_id_counts[eid] = explicit_id_counts.get(eid, 0) + 1
    explicit_ids = [bool(eid) and explicit_id_counts.get(eid, 0) == 1 for eid in raw_explicit_ids]

    sig_counts = {}
    item_sigs = []
    for item in items:
        sig = _item_content_signature(item)
        item_sigs.append(sig)
        sig_counts[sig] = sig_counts.get(sig, 0) + 1

    ledger_path = _resolve_attachment_state_file(state_file)
    clean_uri = _sanitize_shareable_url(uri)
    unique_sig_keys = sorted({_session_registry_key(s) for s in item_sigs})
    item_already_saved = [False] * len(items)
    item_unverified_explicit = [False] * len(items)
    item_session_ids = [''] * len(items)
    reset_detected = False
    last_status = 201
    last_sid = make_session_id(items)

    with _item_create_locks(ledger_path, unique_sig_keys):
        with _session_registry_lock(ledger_path):
            reg = _load_session_registry(ledger_path)

        known_groups = {}
        new_indices = []
        for i, sig in enumerate(item_sigs):
            if sig_counts.get(sig, 0) == 1:
                entry = (reg.get('parents') or {}).get(_session_registry_key(sig))
                if isinstance(entry, dict) and entry.get('session_id') and entry.get('item_id'):
                    items[i]['id'] = entry['item_id']
                    item_session_ids[i] = entry['session_id']
                    known_groups.setdefault(entry['session_id'], []).append(i)
                    continue
            new_indices.append(i)

        new_sid = None
        reused_legacy_ids = None
        if new_indices:
            new_items = [items[i] for i in new_indices]
            new_default_sid = _allocate_new_session_id(reg, new_items)
            if not any(explicit_ids[i] for i in new_indices):
                legacy_mode, adopted_sid, adopted_ids, cand_sid = _resolve_legacy_session_for_new_items(
                    ledger_path,
                    reg,
                    new_items,
                    new_default_sid,
                    adopt_legacy_session=adopt_legacy_session,
                    ignore_legacy_session=ignore_legacy_session,
                )
                if legacy_mode == 'pending':
                    return (
                        412,
                        f'检测到弱书目旧会话候选 (session: {cand_sid})，但缺少可核验的文章级页面标识，拒绝自动合并；请核对 Zotero 后使用 --adopt-legacy-session {cand_sid} 或 --new-session 重试',
                    )
                if legacy_mode == 'adopt':
                    new_sid = adopted_sid
                    reused_legacy_ids = adopted_ids
                else:
                    new_sid = new_default_sid
            else:
                new_sid = new_default_sid

            occ_counts = {}
            for pos, i in enumerate(new_indices):
                sig = item_sigs[i]
                occ = occ_counts.get(sig, 0)
                occ_counts[sig] = occ + 1
                item_session_ids[i] = new_sid
                if explicit_ids[i]:
                    continue
                if reused_legacy_ids is not None:
                    items[i]['id'] = reused_legacy_ids[pos]
                else:
                    items[i]['id'] = make_item_id(new_sid, items[i], occ)

        groups = [(sid, idxs) for sid, idxs in known_groups.items()]
        if new_indices and new_sid is not None:
            groups.append((new_sid, new_indices))

        if groups:
            last_sid = groups[-1][0]
        for grp_sid, grp_idxs in groups:
            grp_items = [items[i] for i in grp_idxs]
            grp_sigs = [item_sigs[i] for i in grp_idxs]
            data = {
                'sessionID': grp_sid,
                'uri': clean_uri,
                'items': grp_items,
            }
            with _session_lock(ledger_path, LEDGER_NAMESPACE, grp_sid):
                prev_session_state = _get_session_state(ledger_path, LEDGER_NAMESPACE, grp_sid)
                _set_session_state(ledger_path, LEDGER_NAMESPACE, grp_sid, 'uncertain_create')
                status, resp = zotero_request('saveItems', data)
                if status == 201:
                    if grp_sid in known_groups:
                        reset_detected = True
                    # Fresh Zotero session (including metadata-only saves after restart) invalidates stale attachment receipts atomically.
                    _clear_session_ledger(ledger_path, LEDGER_NAMESPACE, grp_sid)
                    _record_session_parents(ledger_path, grp_sid, grp_items, grp_sigs, sig_counts, fresh_session=True)
                    for i in grp_idxs:
                        item_already_saved[i] = False
                elif status == 409:
                    if prev_session_state == 'uncertain_create':
                        _demote_session_receipts(ledger_path, LEDGER_NAMESPACE, grp_sid)
                    else:
                        _set_session_state(ledger_path, LEDGER_NAMESPACE, grp_sid, None)
                    if grp_sid == new_sid and reused_legacy_ids is not None and not any(explicit_ids[i] for i in grp_idxs):
                        _record_session_parents(ledger_path, grp_sid, grp_items, grp_sigs, sig_counts, fresh_session=False, allow_adopted_409=True)
                    elif grp_sid == new_sid:
                        for i in grp_idxs:
                            if explicit_ids[i]:
                                item_unverified_explicit[i] = True
                    for i in grp_idxs:
                        item_already_saved[i] = True
                elif status in (-1, 0):
                    # Connection drop / timeout after sending saveItems: demote all existing session receipts per-item.
                    _demote_session_receipts(ledger_path, LEDGER_NAMESPACE, grp_sid)
                else:
                    _set_session_state(ledger_path, LEDGER_NAMESPACE, grp_sid, prev_session_state or None)

            if status == 500:
                detail = resp.get('error', '') if resp else ''
                if 'libraryEditable' in str(resp):
                    return 500, '目标文库为只读，请在 Zotero 中切换到可写的分类'
                return 500, f'Zotero 内部错误: {detail}'
            if status == 0:
                return 0, 'Zotero 未运行或连接被拒绝'
            if status == -1:
                return -1, f'请求超时 ({HTTP_TIMEOUT}s)，Zotero 可能正在处理大量数据'
            if status not in (201, 409):
                return status, f'未知错误，HTTP {status}'
            last_status = status
            last_sid = grp_sid

    any_created = any(not saved for saved in item_already_saved)
    if any_created:
        msg = f'保存成功 (session: {last_sid})'
    else:
        msg = f'这批论文已保存过，无需重复添加 (session: {last_sid})'
    if reset_detected:
        msg += '\n  [警告] 检测到 Zotero 会话已重置(可能已重启)，Connector 无法将附件补挂到重启前已入库的旧父项，本次已创建新父项；如需跨重启去重并向原父项补传，请使用 Web API (scripts/export_to_zotero.py) 或在 Zotero 中合并重复项'

    # Handle PDF attachments for both newly saved (201) and already-saved retries (409)
    requested_attachments = [
        att for att in (attachments or [])
        if str(att.get('pdfUrl') or '').strip()
    ]
    if requested_attachments and last_status in (201, 409):
        # Check if target collection supports files
        col = get_selected_collection()
        files_editable = col.get('filesEditable', True) if col else True

        if files_editable:
            pdf_results = []
            att_failures = 0
            for att in requested_attachments:
                pdf_url = att.get('pdfUrl', '')
                title = att.get('title', 'Full Text PDF')
                att_cookies = att['cookies'] if 'cookies' in att else cookies
                if 'itemIndex' not in att or att.get('itemIndex') is None:
                    if len(items) == 1:
                        idx = 0
                    else:
                        pdf_results.append(f'  PDF 缺少必填关联索引 itemIndex (多篇批次禁止默认挂载到首项): {title}')
                        att_failures += 1
                        continue
                else:
                    idx = att.get('itemIndex')
                if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx >= len(items):
                    pdf_results.append(f'  PDF 关联索引越界: itemIndex={idx!r}')
                    att_failures += 1
                    continue

                if not explicit_ids[idx] and sig_counts.get(item_sigs[idx], 0) > 1:
                    pdf_results.append(
                        f'  PDF 归属待确认(同批存在无法区分的重复书目签名，拒绝自动挂载以防错挂): {title}'
                    )
                    att_failures += 1
                    continue

                item_id = items[idx]['id']
                item_sid = item_session_ids[idx] or last_sid
                item_saved = item_already_saved[idx]
                ledger_key = _make_ledger_key(item_sid, item_id)
                force_idx = source_indices[idx] if source_indices is not None and idx < len(source_indices) else idx
                item_forced = bool(force_attachments) or _item_matches_force_targets(items[idx], force_idx, item_id, force_items)

                if item_unverified_explicit[idx] and not item_forced:
                    pdf_results.append(
                        f'  PDF 归属待确认(已有会话 {item_sid} 缺少本地已确认的显式父项映射，无法核实 id={item_id!r} 是否与建项时一致，拒绝自动挂载以防错挂；核对后可用 --force-item {item_id} 重试): {title}'
                    )
                    att_failures += 1
                    continue

                print(f'  下载 PDF: {_sanitize_shareable_url(pdf_url)[:80]}...', file=sys.stderr)
                pdf_bytes, ct = download_pdf(pdf_url, cookies=att_cookies)

                if pdf_bytes is None:
                    pdf_results.append(f'  PDF 下载失败: {ct}')
                    att_failures += 1
                    continue

                content_token = _pdf_content_token(pdf_bytes)
                with _attachment_upload_lock(ledger_path, ledger_key):
                    session_uncertain = _get_session_state(ledger_path, LEDGER_NAMESPACE, item_sid) == 'uncertain_create'
                    if not item_forced:
                        if _ledger_has_pending_upload(ledger_path, ledger_key, content_token):
                            pdf_results.append(
                                f'  PDF 结果待核对(上次上传响应丢失或写账失败，跳过盲目重传；请核对 Zotero 后使用 --force-item {item_id} 或 --force-attachments 重试): {title}'
                            )
                            att_failures += 1
                            continue
                        if _ledger_has_unverified_receipt(ledger_path, ledger_key, content_token) or (
                            session_uncertain and _ledger_has_confirmed_receipt(ledger_path, item_sid, item_id, content_token)
                        ):
                            pdf_results.append(
                                f'  PDF 会话代次待确认(上次创建响应丢失，该条目旧回执未核实；请核对 Zotero 后使用 --force-item {item_id} 或 --force-attachments 重试): {title}'
                            )
                            att_failures += 1
                            continue
                        if _ledger_has_confirmed_receipt(ledger_path, item_sid, item_id, content_token):
                            pdf_results.append(f'  PDF 已存在(跳过重复上传): {title}')
                            continue

                    _mark_pending_upload(ledger_path, ledger_key, content_token)
                    print(f'  上传 PDF 到 Zotero ({len(pdf_bytes)} bytes)...', file=sys.stderr)
                    att_status, att_err = save_attachment(item_sid, item_id, pdf_bytes, pdf_url, title=title)
                    if item_saved and att_status in (400, 404, 500):
                        for legacy_id in _legacy_parent_ids(item_id, ('cnki', 'pm')):
                            alt_status, alt_err = save_attachment(item_sid, legacy_id, pdf_bytes, pdf_url, title=title)
                            if alt_status == 201 or alt_status in (-1, 0):
                                att_status, att_err = alt_status, alt_err
                                break
                    if att_status == 201:
                        try:
                            _commit_uploaded_attachment(ledger_path, ledger_key, content_token)
                        except OSError as exc:
                            pdf_results.append(
                                f'  PDF 已上传但本地写账失败(已保留待核对状态，请勿盲目重传；核对 Zotero 后可用 --force-item {item_id} 覆盖): {title} ({exc})'
                            )
                            att_failures += 1
                            continue
                        pdf_results.append(f'  PDF 已附加: {title} ({len(pdf_bytes) // 1024}KB)')
                    elif att_status in (-1, 0):
                        # Upload response lost: retain pending marker to prevent blind duplicate uploads on retry.
                        pdf_results.append(
                            f'  PDF 上传结果待核对(HTTP {att_status} 响应丢失；核对 Zotero 后可用 --force-item {item_id} 或 --force-attachments 重试): {att_err or ""}'
                        )
                        att_failures += 1
                    else:
                        # Deterministic HTTP rejection (200/409/400/500): clear pending marker and fail.
                        _clear_pending_upload(ledger_path, ledger_key, content_token)
                        pdf_results.append(f'  PDF 上传失败: HTTP {att_status} {att_err or ""}')
                        att_failures += 1

            if pdf_results:
                msg += '\n' + '\n'.join(pdf_results)
            if att_failures > 0:
                return 207, msg
        else:
            msg += f'\n  (目标分类不支持文件附件，{len(requested_attachments)} 个 PDF 未保存)'
            return 207, msg

    return 201, msg


def main():
    """Main entry point. Accepts JSON paper data from stdin or file argument."""
    parser = argparse.ArgumentParser(description='Push CNKI paper metadata and PDFs to Zotero Connector.')
    parser.add_argument('input_file', nargs='?', help='JSON file path (reads stdin if omitted)')
    parser.add_argument('--list', action='store_true', help='List current Zotero collection')
    parser.add_argument('--force-attachments', action='store_true', help='Force re-upload for all attachments')
    parser.add_argument('--force-item', action='append', default=[], help='Force re-upload for specific item ID/index/DOI')
    parser.add_argument('--adopt-legacy-session', nargs='?', const='auto', default=None, help='Adopt verified/weak legacy CNKI session ID')
    parser.add_argument('--new-session', action='store_true', help='Ignore legacy CNKI session candidates and create a new session')
    args = parser.parse_args()

    if args.list:
        list_collections()
        return

    # Check Zotero is running
    status, _ = zotero_request('ping')
    if status == 0:
        print('Error: Zotero 未运行。请启动 Zotero 桌面端。')
        sys.exit(1)

    # Show current collection
    col = get_selected_collection()
    if col:
        print(f'Zotero 当前分类: {col.get("name", "?")}')

    # Read paper data from stdin or file
    if args.input_file:
        with open(args.input_file, 'r', encoding='utf-8') as f:
            paper_data = json.load(f)
    else:
        paper_data = json.load(sys.stdin)

    # Handle both single paper and array
    if isinstance(paper_data, list):
        papers = paper_data
    elif 'items' in paper_data:
        # Already in Zotero format
        status, msg = save_items(
            paper_data['items'],
            paper_data.get('uri', ''),
            attachments=paper_data.get('attachments'),
            force_attachments=args.force_attachments,
            force_items=args.force_item,
            adopt_legacy_session=args.adopt_legacy_session,
            ignore_legacy_session=args.new_session,
        )
        if status == 201:
            print(f'成功: {msg} ({len(paper_data["items"])} 篇)')
        else:
            print(f'失败: {msg}')
            sys.exit(1)
        return
    else:
        papers = [paper_data]

    # Build Zotero items and bind attachments/cookies strictly to original JSON index
    valid_papers = []
    items = []
    source_indices = []
    attachments = []
    for orig_idx, p in enumerate(papers):
        if not isinstance(p, dict):
            continue
        built = None
        if 'itemType' in p:
            built = p
        elif p.get('ELEARNING'):
            parsed = parse_elearning(p['ELEARNING'])
            # Merge explicit JSON fields over parsed ELEARNING fields when non-empty
            for k in ['title', 'authors', 'journal', 'year', 'pubTime', 'pubDate',
                       'keywords', 'abstract', 'volume', 'issue', 'pages',
                       'issn', 'dbcode', 'dbname', 'filename', 'clcCode',
                       'journalEN', 'foundation', 'downloadCount', 'album',
                       'publicationTag', 'cif', 'aif', 'pageUrl', 'doi', 'DOI', 'url', 'link']:
                if k in p and p[k]:
                    parsed[k] = p[k]
            built = build_zotero_item(parsed)
        elif 'title' in p:
            built = build_zotero_item(p)

        if built is None:
            continue
        item_idx = len(items)
        valid_papers.append(p)
        items.append(built)
        source_indices.append(orig_idx)
        if p.get('pdfUrl'):
            attachments.append({
                'itemIndex': item_idx,
                'pdfUrl': p['pdfUrl'],
                'title': p.get('pdfTitle', 'Full Text PDF'),
                'cookies': p.get('cookies', ''),
            })

    if not items:
        print('Error: 无有效论文数据。')
        sys.exit(1)

    uri = _sanitize_shareable_url(valid_papers[0].get('pageUrl', valid_papers[0].get('link', valid_papers[0].get('url', ''))))
    status, msg = save_items(
        items,
        uri,
        attachments=attachments,
        force_attachments=args.force_attachments,
        force_items=args.force_item,
        adopt_legacy_session=args.adopt_legacy_session,
        ignore_legacy_session=args.new_session,
        source_indices=source_indices,
    )
    if status == 201:
        print(f'成功: {msg} ({len(items)} 篇)')
        for item in items:
            print(f'  - {item.get("title", "?")}')
    else:
        print(f'失败: {msg}')
        sys.exit(1)


if __name__ == '__main__':
    main()
