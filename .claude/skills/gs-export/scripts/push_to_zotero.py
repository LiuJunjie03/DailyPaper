#!/usr/bin/env python3
"""Push PubMed/Google Scholar paper data to Zotero via local Connector API.

Three-step flow (Zotero 7.x saveItems ignores attachments field):
1. saveItems      — save metadata
2. download_pdf   — download PDF binary via Python urllib
3. saveAttachment — upload PDF binary to Zotero, linked to parent item

Session strategy: deterministic sessionID derived from content hash.
- 201 = saved successfully
- 409 = SESSION_EXISTS = already saved (idempotent, treat as success)
"""

import hashlib
import io
import ipaddress
import json
import re
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

if getattr(sys.stdout, 'buffer', None) is not None and (getattr(sys.stdout, 'encoding', '') or '').lower() != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
if getattr(sys.stderr, 'buffer', None) is not None and (getattr(sys.stderr, 'encoding', '') or '').lower() != 'utf-8':
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

ZOTERO_API = 'http://127.0.0.1:23119/connector'
HTTP_TIMEOUT = 15
PDF_DOWNLOAD_TIMEOUT = 60
MAX_PDF_BYTES = 50 * 1024 * 1024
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
        return -1, {'error': f'Request timeout ({timeout}s)'}


def make_session_id(items):
    """Generate deterministic sessionID from item content (titles hash)."""
    key = '|'.join(sorted(item.get('title', '') for item in items))
    return hashlib.md5(key.encode('utf-8', errors='surrogateescape')).hexdigest()[:12]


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
        print('Error: Cannot connect to Zotero. Please ensure Zotero desktop is running.')
        return
    print(f'Current collection: {data.get("name", "?")} (ID: {data.get("id", "?")})')
    print(f'Library: {data.get("libraryName", "?")}')
    print()
    print('Available collections:')
    for t in data.get('targets', []):
        indent = '  ' * t.get('level', 0)
        recent = ' *' if t.get('recent') else ''
        print(f'  {indent}{t["name"]} (ID: {t["id"]}){recent}')


def parse_pubmed_authors(author_str):
    """Parse PubMed author string into Zotero creator list.

    PubMed format: "LastName Initials" e.g. "Váša F, Mišić B"
    or "LastName ForeName" e.g. "Smith John A"
    """
    if not author_str:
        return []
    authors = []
    for name in re.split(r',\s*', author_str):
        name = name.strip()
        if not name:
            continue
        parts = name.split(' ', 1)
        if len(parts) == 2:
            authors.append({
                'lastName': parts[0],
                'firstName': parts[1],
                'creatorType': 'author'
            })
        else:
            authors.append({
                'name': name,
                'creatorType': 'author'
            })
    return authors


def build_zotero_item(paper):
    """Build Zotero item JSON from PubMed paper data."""
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    # Parse authors
    if isinstance(paper.get('authors'), list) and paper['authors']:
        if isinstance(paper['authors'][0], dict):
            creators = []
            for a in paper['authors']:
                if 'lastName' in a:
                    creators.append({
                        'lastName': a['lastName'],
                        'firstName': a.get('firstName', a.get('initials', '')),
                        'creatorType': 'author'
                    })
                elif 'name' in a:
                    parts = a['name'].split(' ', 1)
                    if len(parts) == 2:
                        creators.append({
                            'lastName': parts[0],
                            'firstName': parts[1],
                            'creatorType': 'author'
                        })
                    else:
                        creators.append({
                            'name': a['name'],
                            'creatorType': 'author'
                        })
        else:
            creators = parse_pubmed_authors(', '.join(paper['authors']))
    elif isinstance(paper.get('authors'), str):
        creators = parse_pubmed_authors(paper['authors'])
    else:
        creators = []

    item = {
        'itemType': 'journalArticle',
        'title': paper.get('title', ''),
        'abstractNote': paper.get('abstract', ''),
        'date': paper.get('pubDate') or paper.get('pubdate', ''),
        'language': paper.get('language', 'en'),
        'libraryCatalog': paper.get('libraryCatalog', 'PubMed'),
        'accessDate': now,
        'volume': paper.get('volume', ''),
        'pages': paper.get('pages', ''),
        'publicationTitle': paper.get('journal') or paper.get('fulljournalname', ''),
        'journalAbbreviation': paper.get('journalAbbr') or paper.get('source', ''),
        'issue': paper.get('issue', ''),
        'DOI': paper.get('doi', ''),
        'url': f'https://pubmed.ncbi.nlm.nih.gov/{paper["pmid"]}/' if paper.get('pmid') else '',
        'creators': creators,
        'tags': [{'tag': k, 'type': 1} for k in paper.get('keywords', [])],
        'attachments': [],
    }

    # ISSN
    if paper.get('issn'):
        item['ISSN'] = paper['issn']

    # Extra field with PMID and other metadata
    extra_parts = []
    if paper.get('pmid'):
        extra_parts.append(f'PMID: {paper["pmid"]}')
    if paper.get('pmcid'):
        extra_parts.append(f'PMCID: {paper["pmcid"]}')
    if paper.get('pubtype'):
        pub_types = paper['pubtype'] if isinstance(paper['pubtype'], str) else ', '.join(paper['pubtype'])
        extra_parts.append(f'Publication Type: {pub_types}')
    if extra_parts:
        item['extra'] = '\n'.join(extra_parts)

    return item


def save_items(items, uri=''):
    """Push items to Zotero via saveItems API. Returns (status, msg, session_id).

    Uses deterministic sessionID (content hash) for idempotency:
    - 201 = saved successfully
    - 409 = same items already saved in this Zotero session (success)
    """
    session_id = make_session_id(items)

    for i, item in enumerate(items):
        if 'id' not in item:
            item['id'] = f'pm_{session_id}_{i}'

    data = {
        'sessionID': session_id,
        'uri': uri,
        'items': items
    }
    status, resp = zotero_request('saveItems', data)

    if status == 201:
        msg = f'Saved successfully (session: {session_id})'
    elif status == 409:
        msg = f'Already saved, no duplicate added (session: {session_id})'
    elif status == 500:
        detail = resp.get('error', '') if resp else ''
        if 'libraryEditable' in str(resp):
            return 500, 'Target library is read-only.', session_id
        return 500, f'Zotero internal error: {detail}', session_id
    elif status == 0:
        return 0, 'Zotero is not running or connection refused.', session_id
    elif status == -1:
        return -1, f'Request timeout ({HTTP_TIMEOUT}s)', session_id
    else:
        return status, f'Unknown error, HTTP {status}', session_id

    return 201, msg, session_id


def resolve_pdf_url(paper):
    """Get the best PDF URL from paper data."""
    pdf_url = paper.get('pdfUrl') or paper.get('fullTextUrl') or ''
    if pdf_url:
        return pdf_url
    if paper.get('pmcid'):
        pmcid = paper['pmcid']
        if not pmcid.startswith('PMC'):
            pmcid = f'PMC{pmcid}'
        return f'https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/pdf/'
    return ''


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_public_http_url(url, *, getaddrinfo_fn=socket.getaddrinfo):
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
    except ValueError as exc:
        if 'disallowed resolved ip' in str(exc):
            raise
        infos = getaddrinfo_fn(host, port, type=socket.SOCK_STREAM)
        if not infos:
            raise ValueError(f'dns resolution failed for {host}')
        for entry in infos:
            _check_ip(entry[4][0].split('%', 1)[0])
    return raw, host


def download_pdf(
    pdf_url,
    timeout=PDF_DOWNLOAD_TIMEOUT,
    *,
    max_bytes=MAX_PDF_BYTES,
    max_redirects=5,
    getaddrinfo_fn=socket.getaddrinfo,
    opener=None,
):
    """Download PDF from verified public URL with bounded streaming and pre-read size/type checks."""
    try:
        current_url, _host = _validate_public_http_url(pdf_url, getaddrinfo_fn=getaddrinfo_fn)
    except ValueError as exc:
        return None, f'Unsafe URL: {exc}'

    http_opener = opener or urllib.request.build_opener(_NoRedirectHandler())
    for _hop in range(max_redirects + 1):
        req = urllib.request.Request(current_url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                           '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
            'Accept': 'application/pdf,*/*',
        })
        try:
            resp = http_opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = (e.headers.get('Location') or '').strip() if e.headers else ''
                e.close()
                if not loc:
                    return None, f'HTTP {e.code} redirect without Location'
                try:
                    current_url, _host = _validate_public_http_url(
                        urljoin(current_url, loc), getaddrinfo_fn=getaddrinfo_fn
                    )
                except ValueError as v_exc:
                    return None, f'Redirect blocked: {v_exc}'
                continue
            return None, f'HTTP {e.code}'
        except urllib.error.URLError as e:
            return None, f'URL error: {e.reason}'
        except TimeoutError:
            return None, f'Download timeout ({timeout}s)'
        except Exception as e:
            return None, str(e)

        try:
            content_type = resp.headers.get('Content-Type', '') or ''
            ctype_low = content_type.lower()
            if ctype_low and any(bad in ctype_low for bad in ('text/html', 'application/xhtml', 'application/json', 'text/plain')):
                return None, f'Not a PDF (Content-Type: {content_type})'
            clen = resp.headers.get('Content-Length')
            if clen and str(clen).strip().isdigit() and int(str(clen).strip()) > max_bytes:
                return None, f'PDF exceeds max size ({clen} > {max_bytes} bytes)'

            chunks = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None, f'PDF exceeds max size ({max_bytes} bytes)'
                chunks.append(chunk)
            data = b''.join(chunks)

            if len(data) < 1024:
                return None, f'Too small ({len(data)} bytes), likely a redirect page'
            if b'%PDF-' not in data[:1024]:
                return None, f'Not a PDF (Content-Type: {content_type})'

            return data, None
        finally:
            close_fn = getattr(resp, 'close', None)
            if callable(close_fn):
                close_fn()

    return None, 'Too many redirects'


def save_attachment(session_id, parent_item_id, pdf_bytes, pdf_url,
                    title='Full Text PDF'):
    """Upload PDF binary to Zotero via /connector/saveAttachment.

    Body = raw PDF bytes. Metadata in X-Metadata header.
    parentItemID links the attachment to the parent item from saveItems.
    sessionID must match the saveItems session.
    """
    metadata = json.dumps({
        'id': parent_item_id + '_pdf',
        'parentItemID': parent_item_id,
        'title': title,
        'url': pdf_url,
        'contentType': 'application/pdf',
    }, ensure_ascii=False)

    url = f'{ZOTERO_API}/saveAttachment?sessionID={session_id}'
    req = urllib.request.Request(url, data=pdf_bytes, headers={
        'Content-Type': 'application/pdf',
        'X-Metadata': metadata,
        'Content-Length': str(len(pdf_bytes)),
    })

    try:
        resp = urllib.request.urlopen(req, timeout=60)
        return resp.status, resp.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', errors='replace')
    except urllib.error.URLError:
        return 0, 'Connection refused'
    except TimeoutError:
        return -1, 'Timeout'


def main():
    """Main entry point. Accepts JSON paper data from file argument."""
    if len(sys.argv) > 1 and sys.argv[1] == '--list':
        list_collections()
        return

    # Check Zotero is running
    status, _ = zotero_request('ping')
    if status == 0:
        print('Error: Zotero is not running. Please start Zotero desktop.')
        sys.exit(1)

    # Show current collection
    col = get_selected_collection()
    if col:
        print(f'Zotero collection: {col.get("name", "?")}')

    # Read paper data from file argument
    if len(sys.argv) > 1 and sys.argv[1] != '--list':
        with open(sys.argv[1], 'r', encoding='utf-8') as f:
            paper_data = json.load(f)
    else:
        paper_data = json.load(sys.stdin)

    # Handle both single paper and array
    if isinstance(paper_data, list):
        papers = paper_data
    elif 'items' in paper_data:
        status, msg, _ = save_items(paper_data['items'], paper_data.get('uri', ''))
        if status == 201:
            print(f'Success: {msg} ({len(paper_data["items"])} papers)')
        else:
            print(f'Failed: {msg}')
            sys.exit(1)
        return
    else:
        papers = [paper_data]

    # Build Zotero items
    items = []
    for p in papers:
        if 'itemType' in p:
            items.append(p)
        else:
            items.append(build_zotero_item(p))

    if not items:
        print('Error: No valid paper data.')
        sys.exit(1)

    # Step 1: Save metadata
    uri = f'https://pubmed.ncbi.nlm.nih.gov/{papers[0].get("pmid", "")}/' if papers[0].get('pmid') else ''
    status, msg, session_id = save_items(items, uri)
    if status != 201:
        print(f'Failed: {msg}')
        sys.exit(1)

    print(f'Success: {msg} ({len(items)} papers)')
    for item in items:
        print(f'  - {item.get("title", "?")}')

    # Steps 2 & 3: Download PDFs and attach to Zotero items
    pdf_ok = 0
    pdf_fail = 0
    for i, (paper, item) in enumerate(zip(papers, items)):
        pdf_url = resolve_pdf_url(paper)
        if not pdf_url:
            continue

        item_id = item.get('id', f'pm_{session_id}_{i}')

        pdf_bytes, err = download_pdf(pdf_url)
        if not pdf_bytes:
            print(f'  PDF skip: {err} ({pdf_url[:80]})')
            pdf_fail += 1
            continue

        att_status, att_msg = save_attachment(session_id, item_id, pdf_bytes, pdf_url)
        if att_status in (200, 201):
            size_mb = len(pdf_bytes) / 1024 / 1024
            print(f'  PDF attached ({size_mb:.1f} MB): {item.get("title", "?")[:60]}')
            pdf_ok += 1
        else:
            print(f'  PDF attach failed ({att_status}): {att_msg[:100]}')
            pdf_fail += 1

    if pdf_ok > 0 or pdf_fail > 0:
        print(f'PDFs: {pdf_ok} attached, {pdf_fail} failed')


if __name__ == '__main__':
    main()
