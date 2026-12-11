"""Chromium DevTools Protocol 浏览器自动化工具。

适用于 Microsoft Edge / Google Chrome 等 Chromium 内核浏览器。
安全说明：CDP 默认在 localhost:9222 无认证运行。
仅在受信任的本地环境中使用。请勿在共享机器上暴露 9222 端口。
可通过环境变量 CHROME_DEVTOOLS_URL 覆盖默认地址。
"""
import json
import logging
import os
from contextlib import suppress
from urllib.parse import urlsplit

import requests

logger = logging.getLogger(__name__)


class BrowserScriptError(RuntimeError):
    """Raised when DOM extraction JavaScript throws inside Chromium Runtime.evaluate."""

    def __init__(self, message: str, error_type: str = "ScriptError"):
        super().__init__(message)
        self.error_type = error_type


def cdp_base_url(config: dict, source_config: dict) -> str:
    """获取 Chromium DevTools Protocol 基础 URL"""
    return (
        source_config.get("browser_url")
        or config.get("browser", {}).get("chrome_devtools_url")
        or os.environ.get("CHROME_DEVTOOLS_URL")
        or "http://127.0.0.1:9222"
    ).rstrip("/")


def evaluate_in_chrome(url: str, script: str, source_name: str, config: dict, source_config: dict) -> dict | None:
    """通过 Chromium DevTools Protocol 执行 DOM 提取脚本，并在导航请求发出前校验域名白名单。"""
    timeout = int(source_config.get("browser_timeout", config.get("browser", {}).get("timeout", 30)))
    ws = None
    tab_id = None
    try:
        import websocket
    except ImportError:
        logger.info(f"{source_name} browser backend requires websocket-client; falling back.")
        return None

    allowed_domains = source_config.get("allowed_domains")

    def _url_allowed(target_url: str) -> bool:
        if not allowed_domains:
            return True
        raw_u = str(target_url or "").strip()
        if not raw_u or raw_u == "about:blank":
            return True
        try:
            parts = urlsplit(raw_u)
        except ValueError:
            return False
        if parts.scheme.lower() not in ("http", "https"):
            return False
        host = (parts.hostname or "").strip().lower().rstrip(".")
        if not host:
            return False
        return any(
            (d := str(dom or "").strip().lower().lstrip(".").rstrip("."))
            and (host == d or host.endswith("." + d))
            for dom in allowed_domains
        )

    if not _url_allowed(url):
        logger.warning(f"{source_name} browser blocked off-allowlist initial url before navigation: {url[:80]}")
        return None

    base_url = cdp_base_url(config, source_config)
    try:
        new_tab = requests.put(f"{base_url}/json/new?about:blank", timeout=10)
        if new_tab.status_code not in (200, 201):
            logger.info(f"{source_name} Chromium DevTools unavailable at {base_url}: {new_tab.status_code}")
            return None

        tab = new_tab.json()
        tab_id = tab.get("id")
        ws_url = tab.get("webSocketDebuggerUrl")
        if not ws_url:
            logger.info(f"{source_name} browser target has no websocket URL.")
            return None

        ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        message_id = 1
        ws.send(json.dumps({"id": message_id, "method": "Page.enable"}))
        while True:
            message = json.loads(ws.recv())
            if message.get("id") == message_id:
                break

        fetch_enable_id = None
        if allowed_domains:
            message_id += 1
            fetch_enable_id = message_id
            ws.send(json.dumps({
                "id": fetch_enable_id,
                "method": "Fetch.enable",
                "params": {
                    "patterns": [{
                        "urlPattern": "*",
                        "resourceType": "Document",
                        "requestStage": "Request",
                    }]
                },
            }))
            while True:
                enable_msg = json.loads(ws.recv())
                if enable_msg.get("id") == fetch_enable_id:
                    if "error" in enable_msg:
                        logger.warning(f"{source_name} browser Fetch.enable rejected: {enable_msg['error']}")
                        return None
                    break

        def _handle_nav_guard(message: dict) -> bool:
            """Return False if navigation breached allowlist (must abort immediately)."""
            nonlocal message_id
            if fetch_enable_id is not None and message.get("id") == fetch_enable_id and "error" in message:
                logger.warning(f"{source_name} browser Fetch.enable rejected: {message['error']}")
                return False
            if message.get("method") == "Fetch.requestPaused":
                params = message.get("params") or {}
                req_id = params.get("requestId")
                req_url = str((params.get("request") or {}).get("url") or "").strip()
                message_id += 1
                if not _url_allowed(req_url):
                    ws.send(json.dumps({
                        "id": message_id,
                        "method": "Fetch.failRequest",
                        "params": {"requestId": req_id, "errorReason": "AccessDenied"},
                    }))
                    logger.warning(f"{source_name} browser intercepted off-allowlist request before send: {req_url[:80]}")
                    return False
                ws.send(json.dumps({
                    "id": message_id,
                    "method": "Fetch.continueRequest",
                    "params": {"requestId": req_id},
                }))
                return True
            if message.get("method") == "Page.frameNavigated":
                frame = (message.get("params") or {}).get("frame") or {}
                if not frame.get("parentId"):
                    nav_url = str(frame.get("url") or "").strip()
                    if nav_url and not _url_allowed(nav_url):
                        logger.warning(f"{source_name} browser blocked off-allowlist navigation: {nav_url[:80]}")
                        return False
            return True

        message_id += 1
        nav_id = message_id
        ws.send(json.dumps({
            "id": nav_id,
            "method": "Page.navigate",
            "params": {"url": url},
        }))
        while True:
            message = json.loads(ws.recv())
            if not _handle_nav_guard(message):
                return None
            if message.get("method") == "Page.loadEventFired":
                break
            if message.get("id") == nav_id and "error" in message:
                logger.warning(f"{source_name} browser navigation failed: {message['error']}")
                return None

        message_id += 1
        eval_id = message_id
        ws.send(json.dumps({
            "id": eval_id,
            "method": "Runtime.evaluate",
            "params": {
                "expression": f"({script})()",
                "awaitPromise": True,
                "returnByValue": True,
                "timeout": timeout * 1000,
            },
        }))
        while True:
            message = json.loads(ws.recv())
            if not _handle_nav_guard(message):
                return None
            if message.get("id") != eval_id:
                continue
            if "error" in message:
                err_obj = message.get("error") or {}
                err_msg = str(err_obj.get("message") or err_obj or "Runtime.evaluate CDP error")
                logger.warning(f"{source_name} browser CDP error: {err_msg}")
                if source_config.get("raise_on_script_error"):
                    raise BrowserScriptError(err_msg, error_type="CDPError")
                return None
            payload_res = message.get("result") or {}
            details = payload_res.get("exceptionDetails") or message.get("exceptionDetails")
            if details:
                exc_obj = details.get("exception") or {}
                err_type = str(exc_obj.get("className") or exc_obj.get("subtype") or "ScriptError")
                err_desc = str(exc_obj.get("description") or details.get("text") or "Runtime.evaluate exception")
                logger.warning(f"{source_name} browser extraction script failed [{err_type}]: {err_desc}")
                if source_config.get("raise_on_script_error"):
                    raise BrowserScriptError(err_desc, error_type=err_type)
                return {"error": err_desc, "error_type": err_type, "results": []}
            result = payload_res.get("result", {})
            if "value" in result:
                return result["value"]
            if result.get("type") == "undefined":
                return {}
            logger.warning(f"{source_name} browser extraction returned non-JSON result: {result}")
            return None
    except BrowserScriptError:
        raise
    except Exception as e:
        logger.info(f"{source_name} browser backend unavailable, falling back: {e}")
        return None
    finally:
        if ws:
            with suppress(Exception):
                ws.close()
        if tab_id:
            with suppress(Exception):
                requests.get(f"{base_url}/json/close/{tab_id}", timeout=5)
