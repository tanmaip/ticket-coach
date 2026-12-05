# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Polite HTTP with an on-disk cache.

- Every response is cached on disk; a cached answer is always used first.
- ``offline=True`` never touches the network: a cache miss raises
  :class:`OfflineCacheMiss` with the cache path that is missing.
- Online: a fixed User-Agent, a minimum interval between requests, and retries
  with backoff on timeouts, HTTP 429 and 5xx. Only the standard library is used.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

_last_request = 0.0


class OfflineCacheMiss(RuntimeError):
    """--offline was given and a needed response is not in the cache."""


class LookupFailed(RuntimeError):
    """The service could not be reached or kept failing after retries."""


def fetch(url: str, *, data: Optional[bytes], http_cfg: Dict[str, Any]) -> bytes:
    """One HTTP request with rate limiting and retries. Tests replace this function."""
    global _last_request
    delays = list(http_cfg.get("backoff_s", [10, 30, 60]))
    attempts = 1 + int(http_cfg.get("retries", 3))
    last_err: Optional[str] = None
    for i in range(attempts):
        wait = float(http_cfg.get("min_interval_s", 5)) - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, data=data, headers={"User-Agent": http_cfg["user_agent"]})
        if data is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            _last_request = time.monotonic()
            with urllib.request.urlopen(req, timeout=float(http_cfg.get("timeout_s", 120))) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code} {e.reason}"
            if e.code not in (429, 500, 502, 503, 504):
                break                               # a client error will not get better
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = f"{type(e).__name__}: {getattr(e, 'reason', e)}"
        if i < attempts - 1:
            time.sleep(delays[min(i, len(delays) - 1)] if delays else 10)
    raise LookupFailed(f"{urllib.parse.urlsplit(url).netloc}: {last_err}")


def cached_json(path: Path, *, offline: bool, what: str, url: str, data: Optional[bytes],
                http_cfg: Dict[str, Any], refresh: bool = False) -> Any:
    """Return the JSON at ``path``, fetching and saving it first if needed.
    ``refresh`` fetches again even if cached (keeping the cached copy if that fails)."""
    if path.exists() and refresh and not offline:
        try:
            body = fetch(url, data=data, http_cfg=http_cfg)
            doc = json.loads(body)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(doc, sort_keys=True, separators=(",", ":")))
            tmp.replace(path)
            return doc
        except (LookupFailed, ValueError):
            pass                                    # keep using the cached copy
    if path.exists():
        return json.loads(path.read_text())
    if offline:
        raise OfflineCacheMiss(f"--offline: {what} is not in the cache ({path}). "
                               f"Run once without --offline to fetch it.")
    body = fetch(url, data=data, http_cfg=http_cfg)
    doc = json.loads(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True, separators=(",", ":")))
    tmp.replace(path)                               # never leave a half-written cache file
    return doc
