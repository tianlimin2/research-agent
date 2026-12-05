"""带磁盘缓存与指数退避的 HTTP GET。全链路缓存：同一 URL 不重复打外部 API。"""
from __future__ import annotations

import hashlib
import json
import random
import time

import httpx

from . import trace
from .config import cache_dir

USER_AGENT = "research-agent/0.1 (literature research tool)"
_client: httpx.Client | None = None


def _get() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
    return _client


def _cache_path(url: str, params: dict | None):
    key = hashlib.sha256((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()
    d = cache_dir() / "http" / key[:2]
    d.mkdir(parents=True, exist_ok=True)
    return d / key


def get(url: str, params: dict | None = None, *, use_cache: bool = True, max_attempts: int = 5) -> bytes:
    path = _cache_path(url, params)
    if use_cache and path.exists():
        return path.read_bytes()
    delay = 1.0
    for attempt in range(max_attempts):
        try:
            r = _get().get(url, params=params)
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = r.headers.get("retry-after")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else delay
                trace.log("http_retry", url=url, status=r.status_code, wait=wait)
                time.sleep(wait + random.random() * 0.5)
                delay = min(delay * 2, 60)
                continue
            r.raise_for_status()
            if use_cache:
                path.write_bytes(r.content)
            return r.content
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError) as e:
            if attempt == max_attempts - 1:
                raise
            trace.log("http_retry", url=url, error=repr(e), wait=delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)
    raise httpx.HTTPError(f"{url}: {max_attempts} 次重试后仍失败")


def get_json(url: str, params: dict | None = None, **kw) -> dict:
    return json.loads(get(url, params, **kw))


def post_file(url: str, field: str, filename: str, data: bytes, form: dict | None = None, timeout: float = 120) -> bytes:
    r = _get().post(url, files={field: (filename, data)}, data=form or {}, timeout=timeout)
    r.raise_for_status()
    return r.content
