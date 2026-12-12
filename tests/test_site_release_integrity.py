"""Exercise the artifacts a Pages reader actually receives, including incremental builds."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import generate_html


@pytest.fixture
def release(tmp_path):
    data = tmp_path / "data"
    site = tmp_path / "site"
    data.mkdir()
    entries = []
    for month in ("2025-01", "2025-02", "2025-03", "2025-04"):
        row = {
            "id": month, "published": month + "-03", "authors": ["Ada"],
            "title": "Neural surrogate for turbulent flow", "abstract": "A turbulent CFD model.",
            "source": "crossref", "publication_type": "journal", "is_preprint": False,
            "tags": ["流体力学"],
        }
        (data / f"{month}.json").write_text(json.dumps([row]), encoding="utf-8")
        entries.append({"month": month, "count": 1, "preprint_count": 0, "published_count": 1})
    (data / "index.json").write_text(json.dumps(entries), encoding="utf-8")
    generate_html.HTMLGenerator(data, site).run()
    return data, site


def audit(release, *, valid):
    data, site = release
    result = subprocess.run(
        ["node", str(ROOT / "scripts/audit_site_data.cjs"), str(site), str(data)],
        text=True, capture_output=True, cwd=ROOT,
    )
    assert result.returncode == int(not valid), result.stdout + result.stderr
    summary = json.loads(result.stdout)
    assert summary["shown"] == 4
    assert (summary["releaseMismatch"] == 0) == valid


def test_incremental_build_restores_corrupt_files_despite_unchanged_hashes(release):
    data, site = release
    paths = [site / name for name in ("js/app.bundle.js", "css/style.css", "js/main.js")]
    expected = [p.read_bytes() for p in paths]
    for path in paths:
        path.write_bytes(b"/* truncated */")
    audit(release, valid=False)
    generate_html.HTMLGenerator(data, site).run()
    assert [p.read_bytes() for p in paths] == expected
    audit(release, valid=True)


def test_cache_keys_follow_the_actual_published_bytes(release, monkeypatch):
    data, site = release
    templates = site.parent / "templates"
    shutil.copytree(ROOT / "scripts/templates", templates)
    monkeypatch.setattr(generate_html, "__file__", str(templates.parent / "generate_html.py"))

    def digest(asset):
        return hashlib.md5((site / asset).read_bytes()).hexdigest()[:12]

    for asset in ("vendor/katex/katex.min.css", "vendor/katex/katex-esm.js", "chart-4.4.9.umd.js"):
        with (templates / asset).open("ab") as out:
            out.write(b"\n/* local resource update */")
    old_js = digest("js/app.bundle.js")
    generate_html.HTMLGenerator(data, site).run()
    assert old_js == digest("js/app.bundle.js")
    html = (site / "index.html").read_text(encoding="utf-8")
    assert html.count(f"js/app.bundle.js?v={old_js}") == 2
    assert html.count(f'vendor/katex/katex.min.css?v={digest("vendor/katex/katex.min.css")}') == 2
    assert f'window.KATEX_VERSION = "{digest("vendor/katex/katex-esm.js")}";' in html
    assert f'window.CHART_VERSION = "{digest("js/chart-4.4.9.umd.js")}";' in html
    audit(release, valid=True)


@pytest.mark.parametrize("name", [
    "MONTHS_INDEX", "DATA_VERSION", "SMALL_MONTHS_BUNDLE", "FRONTIER_VERSION",
    "ID_ALIASES_VERSION", "modulepreload", "preload", "month-bytes",
])
def test_release_gate_rejects_stale_browser_manifest(release, name):
    _, site = release
    page = site / "index.html"
    html = page.read_text(encoding="utf-8")
    if name == "month-bytes":
        # Whitespace leaves the decoded papers identical but changes the cache key.
        with (site / "data/lite/2025-01.json").open("ab") as out:
            out.write(b" ")
    else:
        if name == "modulepreload":
            changed = html.replace('href="js/app.bundle.js?v=', 'href="js/app.bundle.js?v=dead', 1)
        elif name == "preload":
            changed = html.replace('data/lite/2025-04.json?v=', 'data/lite/2025-04.json?v=dead', 1)
        else:
            changed = re.sub(rf'window\.{name} = [^;]+;', f'window.{name} = [];', html)
        assert changed != html
        page.write_text(changed, encoding="utf-8")
    audit(release, valid=False)


@pytest.mark.parametrize("field", ["count", "early_access_count", "duplicate", "omitted", "citation_count"])
def test_release_audit_detects_stale_source_index_or_citations(release, field):
    data, site = release
    path = data / "index.json"
    entries = json.loads(path.read_text())
    if field == "duplicate":
        entries.append(entries[0])
    elif field == "omitted":
        entries.pop()
        (site / "data/index.json").write_text(json.dumps(entries))
    elif field == "citation_count":
        path = data / "2025-01.json"
        entries = json.loads(path.read_text())
        entries[0][field] = 0
    else:
        entries[0][field] = 2
    path.write_text(json.dumps(entries))
    result = subprocess.run(
        ["node", str(ROOT / "scripts/audit_site_data.cjs"), str(site), str(data)],
        text=True, capture_output=True, cwd=ROOT,
    )
    summary = json.loads(result.stdout)
    assert result.returncode == 1 and summary["recordMismatch" if field == "citation_count" else "sourceIndexMismatch"]


def test_quarantined_paper_not_published_but_in_archive_count(release):
    data, site = release
    path = data / "2025-01.json"
    row = json.loads(path.read_text())[0]
    path.write_text(json.dumps([row, dict(row, id="held", identity_status="conflict")]))
    index = json.loads((data / "index.json").read_text())
    index[0].update(count=2, published_count=2)
    (data / "index.json").write_text(json.dumps(index))
    generate_html.HTMLGenerator(data, site).run()
    assert len(json.loads(path.read_text())) == 2
    assert [r["id"] for r in json.loads((site / "data/lite/2025-01.json").read_text())] == ["2025-01"]
    audit(release, valid=True)
