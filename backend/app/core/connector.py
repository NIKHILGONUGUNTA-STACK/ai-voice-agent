"""Industry-neutral Connector interface for vertical packs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ConnectorError(Exception):
    """Base error raised by any vertical pack connector."""


class ConnectorNotFoundError(ConnectorError):
    """Raised when an opaque resource ref or customer record is not found."""


class ConnectorPolicyError(ConnectorError):
    """Raised when a domain policy rule blocks an operation."""


class BaseConnector(ABC):
    """Abstract connector interface implemented by each vertical pack."""

    name: str

    @abstractmethod
    async def execute(
        self,
        tool_name: str,
        *,
        customer_id: str,
        args: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Execute a vertical tool on behalf of an authenticated customer/entity."""
