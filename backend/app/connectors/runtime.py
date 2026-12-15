"""Production Connector Runtime: SSRF-safe HTTP egress, circuit breakers, timeouts & OTel tracing."""

from __future__ import annotations

import ipaddress
import socket
import time
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

import httpx
from opentelemetry.trace import Status, StatusCode

from app.core.connector import ConnectorError
from app.observability import ERROR_CATEGORY, get_tracer, sanitize_error_category
from app.voice.providers import get_shared_http_client


class ConnectorSSRFError(ConnectorError):
    """Raised when an outbound connector URL fails SSRF / scheme validation."""


class ConnectorUnavailableError(ConnectorError):
    """Raised when downstream service is unreachable, times out, or circuit breaker is OPEN."""


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Per-connector circuit breaker protecting voice turns from cascading downstream stalls."""

    def __init__(self, *, failure_threshold: int = 3, recovery_timeout_s: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at = 0.0

    @property
    def state(self) -> CircuitState:
        if self._state == CircuitState.OPEN and (
            time.monotonic() - self._opened_at >= self.recovery_timeout_s
        ):
            self._state = CircuitState.HALF_OPEN
        return self._state

    def allow_request(self) -> bool:
        return self.state in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def record_success(self) -> None:
        self._failures = 0
        self._state = CircuitState.CLOSED

    def record_failure(self) -> None:
        self._failures += 1
        if self._state == CircuitState.HALF_OPEN or self._failures >= self.failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = time.monotonic()


def _is_blocked_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_egress_url(url: str, *, allow_private: bool = False) -> str:
    """Validate scheme and block private/loopback/metadata IPs to prevent SSRF."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if not allow_private and scheme != "https":
        raise ConnectorSSRFError("Connector URL must use https://")
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ConnectorSSRFError("Invalid connector URL")
    host = parsed.hostname.lower()
    if not allow_private:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".internal"):
            raise ConnectorSSRFError(f"Blocked internal hostname: {host}")
        try:
            if _is_blocked_ip(host):
                raise ConnectorSSRFError(f"Blocked private/reserved IP: {host}")
        except ValueError:
            # Domain name: resolve and verify none of its A/AAAA records are private/metadata IPs
            try:
                infos = socket.getaddrinfo(host, None)
                for info in infos:
                    addr = info[4][0]
                    if _is_blocked_ip(str(addr)):
                        raise ConnectorSSRFError(f"Hostname {host} resolves to blocked IP")
            except socket.gaierror:
                # Allow DNS resolution to fail cleanly at HTTP request time if offline/unresolvable
                pass
    return url.strip()


class ConnectorRuntime:
    """Shared outbound HTTP runtime for real external integrations."""

    def __init__(
        self,
        connector_name: str,
        *,
        timeout_s: float = 4.0,
        allow_private: bool = False,
        failure_threshold: int = 3,
        recovery_timeout_s: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.connector_name = connector_name
        self.timeout_s = timeout_s
        self.allow_private = allow_private
        self.breaker = CircuitBreaker(
            failure_threshold=failure_threshold,
            recovery_timeout_s=recovery_timeout_s,
        )
        self._client = client

    async def request_json(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth: tuple[str, str] | None = None,
    ) -> Any:
        validate_egress_url(url, allow_private=self.allow_private)
        tracer = get_tracer("app.connectors.runtime")
        with tracer.start_as_current_span("connector.http") as span:
            span.set_attribute("connector.name", self.connector_name)
            span.set_attribute("connector.method", method.upper())
            span.set_attribute("connector.circuit_state", str(self.breaker.state))

            if not self.breaker.allow_request():
                span.set_status(Status(StatusCode.ERROR, "circuit_open"))
                span.set_attribute(ERROR_CATEGORY, "circuit_open")
                raise ConnectorUnavailableError(
                    f"Connector {self.connector_name!r} circuit breaker is open"
                )

            client = self._client or get_shared_http_client(self.timeout_s)
            try:
                resp = await client.request(
                    method.upper(),
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    auth=auth,
                    timeout=self.timeout_s,
                )
                if resp.status_code >= 500 or resp.status_code == 429:
                    self.breaker.record_failure()
                    span.set_status(Status(StatusCode.ERROR, f"http_{resp.status_code}"))
                    span.set_attribute(ERROR_CATEGORY, f"http_{resp.status_code}")
                    raise ConnectorUnavailableError(
                        f"Downstream {self.connector_name} returned HTTP {resp.status_code}"
                    )
                resp.raise_for_status()
                self.breaker.record_success()
                return resp.json() if resp.content else {}
            except ConnectorError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                self.breaker.record_failure()
                err_cat = sanitize_error_category(exc)
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, err_cat))
                span.set_attribute(ERROR_CATEGORY, err_cat)
                raise ConnectorUnavailableError(
                    f"Downstream {self.connector_name} failed: {err_cat}"
                ) from exc
            except httpx.HTTPStatusError as exc:
                err_cat = f"http_{exc.response.status_code}"
                span.set_status(Status(StatusCode.ERROR, err_cat))
                span.set_attribute(ERROR_CATEGORY, err_cat)
                raise ConnectorError(f"Connector {self.connector_name} error ({err_cat})") from exc
