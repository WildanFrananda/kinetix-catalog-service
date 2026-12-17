import time
from typing import Dict, List, Sequence
import uuid

import pytest
import redis
from redis.exceptions import NoPermissionError

from core.domain.entities.stock_info import StockInfo
from core.domain.repositories import BinStockServicePort
from core.infrastructure.cache import (
    RedisCachedBinStockClient,
    StockCacheConfig,
    stock_cache_key,
)


class CountingBinStockPort(BinStockServicePort):
    def __init__(self, stock_by_sku: Dict[str, StockInfo]) -> None:
        self._stock = dict(stock_by_sku)
        self.single_calls: List[str] = []
        self.batch_calls: List[List[str]] = []

    def get_bin_stock_info(self, sku: str, merchant_principal_id: str) -> StockInfo:
        self.single_calls.append(sku)
        return self._stock.get(sku, StockInfo.unknown(sku))

    def get_bin_stock_for(
        self, skus: Sequence[str], merchant_principal_id: str
    ) -> Dict[str, StockInfo]:
        self.batch_calls.append(list(skus))
        return {sku: self._stock.get(sku, StockInfo.unknown(sku)) for sku in skus}


def _require_valkey_config() -> StockCacheConfig:
    config = StockCacheConfig.from_env()
    assert config is not None, (
        "REDIS_CACHE_HOST is unset; real-Valkey integration tests must run against a live "
        "Valkey instance and fail instead of skipping."
    )
    return config


def _raw_valkey_client(config: StockCacheConfig) -> redis.Redis:
    return redis.Redis(
        host=config.host,
        port=config.port,
        username=config.username,
        password=config.password,
        protocol=2,
        decode_responses=True,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
        lib_name=None,
        lib_version=None,
    )


class TestRedisStockCacheIntegration:
    def test_single_and_batch_caching_round_trip_against_real_valkey(self) -> None:
        config = _require_valkey_config()
        merchant_id = f"merchant-{uuid.uuid4().hex}"
        sku_a = f"SKU-A-{uuid.uuid4().hex[:8]}"
        sku_b = f"SKU-B-{uuid.uuid4().hex[:8]}"
        sku_unknown = f"SKU-UNK-{uuid.uuid4().hex[:8]}"
        stock_a = StockInfo(sku=sku_a, bin_location="Z1-01", available_quantity=42, reserved_quantity=3)
        stock_b = StockInfo(sku=sku_b, bin_location="Z1-02", available_quantity=7, reserved_quantity=1)

        inner = CountingBinStockPort({sku_a: stock_a, sku_b: stock_b})
        client = RedisCachedBinStockClient.from_config(inner=inner, config=config)

        assert client.get_bin_stock_info(sku_a, merchant_id) == stock_a
        assert client.get_bin_stock_info(sku_a, merchant_id) == stock_a
        assert inner.single_calls == [sku_a]

        batch_first = client.get_bin_stock_for([sku_a, sku_b, sku_unknown], merchant_id)
        assert batch_first == {
            sku_a: stock_a,
            sku_b: stock_b,
            sku_unknown: StockInfo.unknown(sku_unknown),
        }
        assert inner.batch_calls == [[sku_b, sku_unknown]]

        batch_second = client.get_bin_stock_for([sku_a, sku_b], merchant_id)
        assert batch_second == {sku_a: stock_a, sku_b: stock_b}
        assert len(inner.batch_calls) == 1

        raw = _raw_valkey_client(config)
        assert raw.get(stock_cache_key(merchant_id, sku_unknown)) is None
        raw.delete(stock_cache_key(merchant_id, sku_a), stock_cache_key(merchant_id, sku_b))

    def test_cached_entry_expires_after_ttl(self) -> None:
        base_config = _require_valkey_config()
        short_config = StockCacheConfig(
            host=base_config.host,
            port=base_config.port,
            username=base_config.username,
            password=base_config.password,
            ttl_seconds=1,
        )
        merchant_id = f"merchant-{uuid.uuid4().hex}"
        sku = f"SKU-TTL-{uuid.uuid4().hex[:8]}"
        stock = StockInfo(sku=sku, bin_location="T1", available_quantity=15, reserved_quantity=0)
        inner = CountingBinStockPort({sku: stock})
        client = RedisCachedBinStockClient.from_config(inner=inner, config=short_config)

        assert client.get_bin_stock_info(sku, merchant_id) == stock
        assert client.get_bin_stock_info(sku, merchant_id) == stock
        assert len(inner.single_calls) == 1

        time.sleep(1.3)

        assert client.get_bin_stock_info(sku, merchant_id) == stock
        assert len(inner.single_calls) == 2

    def test_scoped_acl_refuses_keys_outside_catalog_prefix_and_disallowed_commands(self) -> None:
        config = _require_valkey_config()
        raw = _raw_valkey_client(config)

        assert raw.ping() is True

        with pytest.raises(NoPermissionError):
            raw.set("order:cart:forbidden", "1", ex=5)

        with pytest.raises(NoPermissionError):
            raw.keys("*")
