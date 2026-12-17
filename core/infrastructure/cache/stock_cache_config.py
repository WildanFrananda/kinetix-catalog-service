from dataclasses import dataclass
import os
from typing import Optional


def _require_non_empty(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"{name} is required when REDIS_CACHE_HOST is configured and has no default."
        )
    return value


def _require_positive_int(name: str, *, maximum: Optional[int] = None) -> int:
    raw = _require_non_empty(name)
    if not (raw.isascii() and raw.isdigit()):
        raise RuntimeError(f"{name} must be a positive integer written in ASCII digits.")
    parsed = int(raw)
    if parsed < 1:
        raise RuntimeError(f"{name} must be at least 1.")
    if maximum is not None and parsed > maximum:
        raise RuntimeError(f"{name} must be at most {maximum}.")
    return parsed


@dataclass(frozen=True)
class StockCacheConfig:
    host: str
    port: int
    username: str
    password: str
    ttl_seconds: int
    socket_connect_timeout: float = 0.1
    socket_timeout: float = 0.15
    max_connections: int = 32

    @classmethod
    def from_env(cls) -> Optional["StockCacheConfig"]:
        host = os.environ.get("REDIS_CACHE_HOST", "").strip()
        if not host:
            return None

        return cls(
            host=host,
            port=_require_positive_int("REDIS_CACHE_PORT", maximum=65535),
            username=_require_non_empty("REDIS_CACHE_USER"),
            password=_require_non_empty("REDIS_CACHE_PASSWORD"),
            ttl_seconds=_require_positive_int("STOCK_CACHE_TTL_SECONDS"),
        )
