from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Sequence, Tuple
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from core.domain.entities.stock_info import StockInfo
from core.domain.repositories import BinStockServicePort
from core.infrastructure.cache.redis_bin_stock_client import (
    KEY_PREFIX,
    RedisCachedBinStockClient,
    StockCacheBackendProtocol,
    StockCachePipelineProtocol,
    stock_cache_key,
)
from core.infrastructure.cache.stock_cache_config import StockCacheConfig
from core.infrastructure.security.token_verifier import TokenVerifier


class RecordingBinStockPort(BinStockServicePort):
    def __init__(self, stock_by_sku: Dict[str, StockInfo]) -> None:
        self._stock = dict(stock_by_sku)
        self.single_calls: List[Tuple[str, str]] = []
        self.batch_calls: List[Tuple[Tuple[str, ...], str]] = []

    def get_bin_stock_info(self, sku: str, merchant_principal_id: str) -> StockInfo:
        self.single_calls.append((sku, merchant_principal_id))
        return self._stock.get(sku, StockInfo.unknown(sku))

    def get_bin_stock_for(
        self, skus: Sequence[str], merchant_principal_id: str
    ) -> Dict[str, StockInfo]:
        self.batch_calls.append((tuple(skus), merchant_principal_id))
        return {sku: self._stock.get(sku, StockInfo.unknown(sku)) for sku in skus}


class FakePipeline(StockCachePipelineProtocol):
    def __init__(self, backend: "InMemoryCacheBackend") -> None:
        self._backend = backend
        self._ops: List[Tuple[str, str, Optional[int]]] = []

    def set(self, name: str, value: str, ex: Optional[int] = None) -> object:
        self._ops.append((name, value, ex))
        return self

    def execute(self) -> object:
        if self._backend.fail_set:
            raise RedisConnectionError("valkey write failed")
        for name, value, ex in self._ops:
            self._backend.data[name] = value
            self._backend.ttls[name] = ex
        return [True for _ in self._ops]


class InMemoryCacheBackend(StockCacheBackendProtocol):
    def __init__(self) -> None:
        self.data: Dict[str, str] = {}
        self.ttls: Dict[str, Optional[int]] = {}
        self.fail_get: bool = False
        self.fail_mget: bool = False
        self.fail_set: bool = False

    def get(self, name: str) -> object:
        if self.fail_get:
            raise RedisConnectionError("valkey get failed")
        return self.data.get(name)

    def mget(self, keys: Sequence[str]) -> object:
        if self.fail_mget:
            raise RedisConnectionError("valkey mget failed")
        return [self.data.get(key) for key in keys]

    def set(self, name: str, value: str, ex: Optional[int] = None) -> object:
        if self.fail_set:
            raise RedisConnectionError("valkey set failed")
        self.data[name] = value
        self.ttls[name] = ex
        return True

    def pipeline(self, transaction: bool = False) -> StockCachePipelineProtocol:
        assert transaction is False
        return FakePipeline(self)


class TestStockCacheConfig:
    def test_returns_none_when_host_is_unset_or_blank(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("REDIS_CACHE_HOST", raising=False)
        assert StockCacheConfig.from_env() is None

        monkeypatch.setenv("REDIS_CACHE_HOST", "   ")
        assert StockCacheConfig.from_env() is None

    def test_loads_valid_configuration(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("REDIS_CACHE_HOST", "kinetix-redis-cache")
        monkeypatch.setenv("REDIS_CACHE_PORT", "6379")
        monkeypatch.setenv("REDIS_CACHE_USER", "catalog")
        monkeypatch.setenv("REDIS_CACHE_PASSWORD", "secret-token")
        monkeypatch.setenv("STOCK_CACHE_TTL_SECONDS", "10")

        config = StockCacheConfig.from_env()

        assert config == StockCacheConfig(
            host="kinetix-redis-cache",
            port=6379,
            username="catalog",
            password="secret-token",
            ttl_seconds=10,
        )

    @pytest.mark.parametrize(
        "missing",
        ["REDIS_CACHE_PORT", "REDIS_CACHE_USER", "REDIS_CACHE_PASSWORD", "STOCK_CACHE_TTL_SECONDS"],
    )
    def test_missing_required_variable_fails_fast(
        self, monkeypatch: pytest.MonkeyPatch, missing: str
    ) -> None:
        monkeypatch.setenv("REDIS_CACHE_HOST", "kinetix-redis-cache")
        monkeypatch.setenv("REDIS_CACHE_PORT", "6379")
        monkeypatch.setenv("REDIS_CACHE_USER", "catalog")
        monkeypatch.setenv("REDIS_CACHE_PASSWORD", "secret-token")
        monkeypatch.setenv("STOCK_CACHE_TTL_SECONDS", "10")
        monkeypatch.setenv(missing, "")

        with pytest.raises(RuntimeError, match=missing):
            StockCacheConfig.from_env()

    @pytest.mark.parametrize(
        ("var_name", "bad_value"),
        [
            ("REDIS_CACHE_PORT", "0"),
            ("REDIS_CACHE_PORT", "65536"),
            ("REDIS_CACHE_PORT", "abc"),
            ("STOCK_CACHE_TTL_SECONDS", "0"),
            ("STOCK_CACHE_TTL_SECONDS", "-5"),
            ("STOCK_CACHE_TTL_SECONDS", "10s"),
        ],
    )
    def test_invalid_numeric_setting_fails_fast(
        self, monkeypatch: pytest.MonkeyPatch, var_name: str, bad_value: str
    ) -> None:
        monkeypatch.setenv("REDIS_CACHE_HOST", "kinetix-redis-cache")
        monkeypatch.setenv("REDIS_CACHE_PORT", "6379")
        monkeypatch.setenv("REDIS_CACHE_USER", "catalog")
        monkeypatch.setenv("REDIS_CACHE_PASSWORD", "secret-token")
        monkeypatch.setenv("STOCK_CACHE_TTL_SECONDS", "10")
        monkeypatch.setenv(var_name, bad_value)

        with pytest.raises(RuntimeError, match=var_name):
            StockCacheConfig.from_env()


class TestStockCacheKey:
    def test_uses_catalog_prefix_and_prevents_delimiter_collisions(self) -> None:
        key_a = stock_cache_key("m:1", "sku-2")
        key_b = stock_cache_key("m", "1:sku-2")

        assert key_a.startswith(KEY_PREFIX)
        assert key_b.startswith(KEY_PREFIX)
        assert key_a != key_b


class TestRedisCachedBinStockClient:
    def test_single_lookup_caches_known_stock_and_avoids_second_grpc_call(self) -> None:
        stock = StockInfo(sku="SKU-1", bin_location="A1", available_quantity=12, reserved_quantity=2)
        inner = RecordingBinStockPort({"SKU-1": stock})
        backend = InMemoryCacheBackend()
        client = RedisCachedBinStockClient(inner=inner, backend=backend, ttl_seconds=10)

        first = client.get_bin_stock_info("SKU-1", "merchant-1")
        second = client.get_bin_stock_info("SKU-1", "merchant-1")

        assert first == stock
        assert second == stock
        assert len(inner.single_calls) == 1
        assert backend.ttls[stock_cache_key("merchant-1", "SKU-1")] == 10

    def test_unknown_stock_is_never_cached(self) -> None:
        inner = RecordingBinStockPort({})
        backend = InMemoryCacheBackend()
        client = RedisCachedBinStockClient(inner=inner, backend=backend, ttl_seconds=10)

        first = client.get_bin_stock_info("SKU-MISSING", "merchant-1")
        second = client.get_bin_stock_info("SKU-MISSING", "merchant-1")

        assert first == StockInfo.unknown("SKU-MISSING")
        assert second == StockInfo.unknown("SKU-MISSING")
        assert len(inner.single_calls) == 2
        assert backend.data == {}

    def test_zero_stock_is_cached_as_known_out_of_stock(self) -> None:
        zero_stock = StockInfo(sku="SKU-0", bin_location="", available_quantity=0, reserved_quantity=0)
        inner = RecordingBinStockPort({"SKU-0": zero_stock})
        backend = InMemoryCacheBackend()
        client = RedisCachedBinStockClient(inner=inner, backend=backend, ttl_seconds=10)

        assert client.get_bin_stock_info("SKU-0", "merchant-1") == zero_stock
        assert client.get_bin_stock_info("SKU-0", "merchant-1") == zero_stock
        assert len(inner.single_calls) == 1

    def test_batch_lookup_fetches_only_missing_skus_and_merges_results(self) -> None:
        stock_a = StockInfo(sku="SKU-A", bin_location="B1", available_quantity=5, reserved_quantity=1)
        stock_b = StockInfo(sku="SKU-B", bin_location="B2", available_quantity=8, reserved_quantity=0)
        inner = RecordingBinStockPort({"SKU-A": stock_a, "SKU-B": stock_b})
        backend = InMemoryCacheBackend()
        client = RedisCachedBinStockClient(inner=inner, backend=backend, ttl_seconds=15)

        client.get_bin_stock_info("SKU-A", "merchant-1")
        result = client.get_bin_stock_for(["SKU-A", "SKU-B", "SKU-A", "SKU-UNKNOWN"], "merchant-1")

        assert result == {
            "SKU-A": stock_a,
            "SKU-B": stock_b,
            "SKU-UNKNOWN": StockInfo.unknown("SKU-UNKNOWN"),
        }
        assert inner.batch_calls == [(("SKU-B", "SKU-UNKNOWN"), "merchant-1")]
        assert stock_cache_key("merchant-1", "SKU-B") in backend.data
        assert stock_cache_key("merchant-1", "SKU-UNKNOWN") not in backend.data

        second = client.get_bin_stock_for(["SKU-A", "SKU-B"], "merchant-1")
        assert second == {"SKU-A": stock_a, "SKU-B": stock_b}
        assert len(inner.batch_calls) == 1

    def test_corrupt_cached_payload_falls_back_to_warehouse(self) -> None:
        stock = StockInfo(sku="SKU-1", bin_location="A1", available_quantity=4, reserved_quantity=0)
        inner = RecordingBinStockPort({"SKU-1": stock})
        backend = InMemoryCacheBackend()
        backend.data[stock_cache_key("merchant-1", "SKU-1")] = "{not-json"
        client = RedisCachedBinStockClient(inner=inner, backend=backend, ttl_seconds=10)

        assert client.get_bin_stock_info("SKU-1", "merchant-1") == stock
        assert len(inner.single_calls) == 1

    def test_fails_open_when_cache_read_or_write_errors(self) -> None:
        stock = StockInfo(sku="SKU-1", bin_location="A1", available_quantity=9, reserved_quantity=1)
        inner = RecordingBinStockPort({"SKU-1": stock})
        backend = InMemoryCacheBackend()
        backend.fail_get = True
        backend.fail_mget = True
        backend.fail_set = True
        client = RedisCachedBinStockClient(inner=inner, backend=backend, ttl_seconds=10)

        assert client.get_bin_stock_info("SKU-1", "merchant-1") == stock
        assert client.get_bin_stock_for(["SKU-1"], "merchant-1") == {"SKU-1": stock}

        backend.fail_get = False
        backend.fail_mget = False
        assert client.get_bin_stock_info("SKU-1", "merchant-1") == stock
        assert client.get_bin_stock_for(["SKU-1"], "merchant-1") == {"SKU-1": stock}


class TestTokenVerifierThreadSafety:
    def test_shared_returns_same_instance_across_concurrent_threads(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JWT_ISSUER", "https://identity.test")
        monkeypatch.setenv("JWT_AUDIENCE", "kinetix")
        monkeypatch.setenv("IDENTITY_JWKS_URL", "http://identity.test/.well-known/jwks.json")
        monkeypatch.setattr(TokenVerifier, "_instance", None)

        with ThreadPoolExecutor(max_workers=8) as pool:
            instances = list(pool.map(lambda _: TokenVerifier.shared(), range(16)))

        first = instances[0]
        assert all(instance is first for instance in instances)
