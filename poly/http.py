"""Shared HTTP client: retries, per-host rate limiting, and an on-disk cache.

The cache matters more than it looks: a scan touches hundreds of endpoints, and
during development you re-run the same scan repeatedly. Caching GETs keeps you
well inside every provider's rate limit.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)


class RateLimiter:
    """Per-host minimum interval between requests. Thread-safe."""

    def __init__(self, intervals: dict[str, float]):
        self._intervals = dict(intervals)
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        interval = self._intervals.get(host)
        if not interval:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                earliest = self._last.get(host, 0.0) + interval
                if now >= earliest:
                    self._last[host] = now
                    return
                delay = earliest - now
            time.sleep(delay)


class HttpError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


class HttpClient:
    """Thin `requests` wrapper. `get_json` is the only method callers need."""

    RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        retries: int = 3,
        cache_dir: Path | None = None,
        cache_ttl: int = 900,
        rate_limit: dict[str, float] | None = None,
        user_agent: str = "poly-fade/0.1",
    ):
        self.timeout = timeout
        self.retries = retries
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl = cache_ttl
        self.limiter = RateLimiter(rate_limit or {})
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    # -- cache ---------------------------------------------------------------

    def _cache_path(self, key: str) -> Path | None:
        if not self.cache_dir:
            return None
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return self.cache_dir / f"{digest}.json"

    def _cache_read(self, key: str) -> Any | None:
        path = self._cache_path(key)
        if path is None or not path.exists():
            return None
        if time.time() - path.stat().st_mtime > self.cache_ttl:
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return None

    def _cache_write(self, key: str, value: Any) -> None:
        path = self._cache_path(key)
        if path is None:
            return
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(value))
            tmp.replace(path)
        except (OSError, TypeError):  # cache failures must never break a scan
            log.debug("cache write failed for %s", key, exc_info=True)

    # -- requests ------------------------------------------------------------

    def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        use_cache: bool = True,
    ) -> Any:
        key = f"GET {url} {json.dumps(params or {}, sort_keys=True)}"
        if use_cache:
            cached = self._cache_read(key)
            if cached is not None:
                return cached
        payload = self._request_json("GET", url, params=params, headers=headers)
        if use_cache:
            self._cache_write(key, payload)
        return payload

    def post_json(
        self,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        auth: tuple[str, str] | None = None,
    ) -> Any:
        return self._request_json(
            "POST", url, data=data, json_body=json_body, headers=headers, auth=auth
        )

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        auth: tuple[str, str] | None = None,
    ) -> Any:
        host = urlparse(url).netloc
        last_error: Exception | None = None

        for attempt in range(self.retries + 1):
            self.limiter.wait(host)
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    json=json_body,
                    headers=headers,
                    auth=auth,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_error = exc
                self._backoff(attempt)
                continue

            if response.status_code in self.RETRY_STATUS and attempt < self.retries:
                self._backoff(attempt, response.headers.get("retry-after"))
                continue

            if response.status_code >= 400:
                raise HttpError(
                    f"{method} {url} -> HTTP {response.status_code}",
                    status=response.status_code,
                    body=response.text[:500],
                )

            try:
                return response.json()
            except ValueError as exc:
                raise HttpError(f"{method} {url} -> non-JSON response") from exc

        raise HttpError(f"{method} {url} failed after {self.retries + 1} attempts") from last_error

    @staticmethod
    def _backoff(attempt: int, retry_after: str | None = None) -> None:
        if retry_after:
            try:
                time.sleep(min(30.0, float(retry_after)))
                return
            except ValueError:
                pass
        time.sleep(min(16.0, 1.5 * (2**attempt)))


def client_from_settings(settings) -> HttpClient:
    rt = settings.runtime
    return HttpClient(
        timeout=rt.http_timeout,
        retries=rt.http_retries,
        cache_dir=rt.cache_dir,
        cache_ttl=rt.cache_ttl_seconds,
        rate_limit=rt.rate_limit,
        user_agent=rt.user_agent,
    )
