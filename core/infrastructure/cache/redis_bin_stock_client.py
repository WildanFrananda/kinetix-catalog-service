import json
import logging
from typing import Dict, List, Optional, Protocol, Sequence, cast
from urllib.parse import quote

import redis
from redis.exceptions import RedisError

from core.domain.entities.stock_info import StockInfo
from core.domain.repositories import BinStockServicePort
from core.infrastructure.cache.stock_cache_config import StockCacheConfig
from core.infrastructure.metrics import STOCK_CACHE_OPERATIONS_TOTAL

logger = logging.getLogger(__name__)

KEY_PREFIX = "catalog:stock:"


class StockCachePipelineProtocol(Protocol):
    def set(self, name: str, value: str, ex: Optional[int] = None) -> object:
        ...

    def execute(self) -> object:
        ...


class StockCacheBackendProtocol(Protocol):
    def get(self, name: str) -> object:
        ...

    def mget(self, keys: Sequence[str]) -> object:
        ...

    def set(self, name: str, value: str, ex: Optional[int] = None) -> object:
        ...

    def pipeline(self, transaction: bool = False) -> StockCachePipelineProtocol:
        ...


def stock_cache_key(merchant_principal_id: str, sku: str) -> str:
    merchant_part = quote(merchant_principal_id, safe="")
    sku_part = quote(sku, safe="")
    return f"{KEY_PREFIX}{merchant_part}:{sku_part}"


def _serialize(stock: StockInfo) -> str:
    return json.dumps(
        {
            "sku": stock.sku,
            "bin_location": stock.bin_location,
            "available_quantity": stock.available_quantity,
            "reserved_quantity": stock.reserved_quantity,
        },
        separators=(",", ":"),
    )


def _deserialize(raw: object, expected_sku: str) -> Optional[StockInfo]:
    if not isinstance(raw, str):
        return None

    try:
        payload = json.loads(raw)
    except ValueError:
        return None

    if not isinstance(payload, dict):
        return None

    available = payload.get("available_quantity")
    reserved = payload.get("reserved_quantity")
    bin_location = payload.get("bin_location")

    if not isinstance(available, int) or isinstance(available, bool):
        return None
    if reserved is not None and (not isinstance(reserved, int) or isinstance(reserved, bool)):
        return None
    if bin_location is not None and not isinstance(bin_location, str):
        return None

    return StockInfo(
        sku=expected_sku,
        bin_location=bin_location,
        available_quantity=available,
        reserved_quantity=reserved,
    )


class RedisCachedBinStockClient(BinStockServicePort):
    def __init__(
        self,
        inner: BinStockServicePort,
        backend: StockCacheBackendProtocol,
        ttl_seconds: int,
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be at least 1.")
        self._inner = inner
        self._backend = backend
        self._ttl_seconds = ttl_seconds

    @classmethod
    def from_config(
        cls,
        inner: BinStockServicePort,
        config: StockCacheConfig,
    ) -> "RedisCachedBinStockClient":
        pool = redis.ConnectionPool(
            host=config.host,
            port=config.port,
            username=config.username,
            password=config.password,
            protocol=2,
            decode_responses=True,
            socket_connect_timeout=config.socket_connect_timeout,
            socket_timeout=config.socket_timeout,
            max_connections=config.max_connections,
            retry_on_timeout=False,
            lib_name=None,
            lib_version=None,
        )
        client: redis.Redis = redis.Redis(connection_pool=pool)
        return cls(
            inner=inner,
            backend=cast(StockCacheBackendProtocol, client),
            ttl_seconds=config.ttl_seconds,
        )

    def get_bin_stock_info(self, sku: str, merchant_principal_id: str) -> StockInfo:
        key = stock_cache_key(merchant_principal_id, sku)
        try:
            raw = self._backend.get(key)
        except RedisError as exc:
            STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="get", outcome="error").inc()
            logger.warning("stock cache get failed for %s; falling back to warehouse: %s", sku, exc)
            return self._inner.get_bin_stock_info(sku, merchant_principal_id)

        cached = _deserialize(raw, sku)
        if cached is not None:
            STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="get", outcome="hit").inc()
            return cached

        STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="get", outcome="miss").inc()
        fresh = self._inner.get_bin_stock_info(sku, merchant_principal_id)
        if fresh.available_quantity is not None:
            try:
                self._backend.set(key, _serialize(fresh), ex=self._ttl_seconds)
            except RedisError as exc:
                STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="set", outcome="error").inc()
                logger.warning("stock cache set failed for %s: %s", sku, exc)
        return fresh

    def get_bin_stock_for(
        self, skus: Sequence[str], merchant_principal_id: str
    ) -> Dict[str, StockInfo]:
        wanted: List[str] = list(dict.fromkeys(skus))
        if not wanted:
            return {}

        keys = [stock_cache_key(merchant_principal_id, sku) for sku in wanted]
        try:
            raw_values = self._backend.mget(keys)
        except RedisError as exc:
            STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="mget", outcome="error").inc()
            logger.warning(
                "stock cache mget failed for %d skus; falling back to warehouse: %s",
                len(wanted),
                exc,
            )
            return self._inner.get_bin_stock_for(wanted, merchant_principal_id)

        if not isinstance(raw_values, list) or len(raw_values) != len(wanted):
            STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="mget", outcome="error").inc()
            return self._inner.get_bin_stock_for(wanted, merchant_principal_id)

        hits: Dict[str, StockInfo] = {}
        missed_skus: List[str] = []
        for sku, raw in zip(wanted, raw_values):
            parsed = _deserialize(raw, sku)
            if parsed is not None:
                hits[sku] = parsed
            else:
                missed_skus.append(sku)

        if hits:
            STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="mget", outcome="hit").inc(len(hits))
        if missed_skus:
            STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="mget", outcome="miss").inc(
                len(missed_skus)
            )

        if not missed_skus:
            return hits

        fetched = self._inner.get_bin_stock_for(missed_skus, merchant_principal_id)
        to_store = [
            (stock_cache_key(merchant_principal_id, sku), _serialize(stock))
            for sku, stock in fetched.items()
            if stock.available_quantity is not None
        ]
        if to_store:
            try:
                pipe = self._backend.pipeline(transaction=False)
                for cache_key, payload in to_store:
                    pipe.set(cache_key, payload, ex=self._ttl_seconds)
                pipe.execute()
            except RedisError as exc:
                STOCK_CACHE_OPERATIONS_TOTAL.labels(operation="set", outcome="error").inc()
                logger.warning("stock cache pipeline set failed for %d skus: %s", len(to_store), exc)

        return {
            sku: hits[sku] if sku in hits else fetched.get(sku, StockInfo.unknown(sku))
            for sku in wanted
        }
