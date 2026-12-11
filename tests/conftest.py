"""pytest 共享 fixture 与配置。"""

import pytest


@pytest.fixture(autouse=True)
def _isolate_zotero_attachment_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "zotero_att_state.json"))
