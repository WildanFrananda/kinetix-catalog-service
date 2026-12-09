from decimal import Decimal
from typing import List

from core.application.services import ProductService
from core.domain.entities import (
    Category,
    CategoryCandidateSuggestion,
    CategorySuggestionResult,
    Product,
    ShippingWeightSuggestion,
)
from core.domain.repositories import ProductInsightPort
from core.infrastructure.grpc.insight_client import InsightGrpcClient
from core.tests.unit.fake_bin_stock_service_port import FakeBinStockServicePort
from core.tests.unit.fake_identity_service_port import FakeIdentityServicePort
from core.tests.unit.fake_product_repository import FakeProductRepository


class _RecordingInsightPort(ProductInsightPort):
    def __init__(self, should_raise: bool = False) -> None:
        self.observed: List[Product] = []
        self._should_raise = should_raise

    def estimate_shipping_weight(
        self,
        title: str,
        description: str,
        category_slug: str = "",
        length_mm: int = 0,
        width_mm: int = 0,
        height_mm: int = 0,
    ) -> ShippingWeightSuggestion:
        return ShippingWeightSuggestion(
            outcome="scored",
            unscored_reason="",
            model_id="kinetix-shipping-weight-lgb",
            model_version="1.0.0",
            lower_grams=290,
            median_grams=425,
            upper_grams=610,
            confidence=0.58,
        )

    def suggest_category(
        self,
        title: str,
        description: str,
        length_mm: int = 0,
        width_mm: int = 0,
        height_mm: int = 0,
        top_k: int = 3,
    ) -> CategorySuggestionResult:
        return CategorySuggestionResult(
            outcome="scored",
            unscored_reason="",
            model_id="kinetix-category-suggest-lgb",
            model_version="1.0.0",
            suggestions=(
                CategoryCandidateSuggestion(
                    category_slug="grocery-beverages",
                    category_name="Grocery & Beverages",
                    probability=0.91,
                ),
            ),
        )

    def observe_created_product(self, product: Product) -> None:
        if self._should_raise:
            raise RuntimeError("insight observer exploded")
        self.observed.append(product)


class TestInsightClientUnit:
    def test_disabled_client_returns_unscored_without_network(self) -> None:
        client = InsightGrpcClient(target_host="")
        w = client.estimate_shipping_weight("Indomie Goreng 5x85g", "mie instan")
        c = client.suggest_category("Indomie Goreng 5x85g", "mie instan")

        assert w.outcome == "unscored"
        assert w.unscored_reason == "disabled"
        assert w.median_grams is None
        assert c.outcome == "unscored"
        assert c.unscored_reason == "disabled"
        assert c.suggestions == ()

    def test_create_product_calls_shadow_observer_without_mutating_weight_or_category(self) -> None:
        repo = FakeProductRepository()
        cat = repo.save_category(Category(id=None, name="Grocery & Beverages", slug="grocery-beverages"))
        insight = _RecordingInsightPort()
        service = ProductService(
            product_repo=repo,
            bin_stock_port=FakeBinStockServicePort(),
            identity_port=FakeIdentityServicePort(),
            insight_port=insight,
        )

        created = service.create_product(
            merchant_principal_id="3c9a77b1-58de-4a01-8f2e-6d4b19c0a8f3",
            data={
                "sku": "INDOMIE-5X85",
                "title": "Indomie Goreng Original 5x85g",
                "description": "mie instan goreng",
                "price": "16000.00",
                "category_id": cat.id,
                "weight_grams": 450,
            },
        )

        assert created.weight_grams == 450
        assert created.category.slug == "grocery-beverages"
        assert len(insight.observed) == 1
        assert insight.observed[0].sku == "INDOMIE-5X85"

    def test_create_product_succeeds_even_when_shadow_observer_raises(self) -> None:
        repo = FakeProductRepository()
        cat = repo.save_category(Category(id=None, name="Footwear", slug="footwear"))
        service = ProductService(
            product_repo=repo,
            bin_stock_port=FakeBinStockServicePort(),
            identity_port=FakeIdentityServicePort(),
            insight_port=_RecordingInsightPort(should_raise=True),
        )

        created = service.create_product(
            merchant_principal_id="3c9a77b1-58de-4a01-8f2e-6d4b19c0a8f3",
            data={
                "sku": "SHOE-42",
                "title": "Running Shoes 42",
                "description": "lightweight sneaker",
                "price": "350000.00",
                "category_id": cat.id,
                "weight_grams": 800,
            },
        )

        assert created.id is not None
        assert created.weight_grams == 800

    def test_suggest_product_metadata_delegates_to_insight_port(self) -> None:
        service = ProductService(
            product_repo=FakeProductRepository(),
            bin_stock_port=FakeBinStockServicePort(),
            identity_port=FakeIdentityServicePort(),
            insight_port=_RecordingInsightPort(),
        )

        res = service.suggest_product_metadata("Indomie Goreng 5x85g", "mie instan")
        assert res.weight.outcome == "scored"
        assert res.weight.median_grams == 425
        assert res.category.outcome == "scored"
        assert res.category.suggestions[0].category_slug == "grocery-beverages"
