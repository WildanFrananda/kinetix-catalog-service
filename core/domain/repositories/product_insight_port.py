from abc import ABC, abstractmethod

from core.domain.entities.product import Product
from core.domain.entities.product_insight import (
    CategorySuggestionResult,
    ShippingWeightSuggestion,
)


class ProductInsightPort(ABC):
    @abstractmethod
    def estimate_shipping_weight(
        self,
        title: str,
        description: str,
        category_slug: str = "",
        length_mm: int = 0,
        width_mm: int = 0,
        height_mm: int = 0,
    ) -> ShippingWeightSuggestion:
        pass

    @abstractmethod
    def suggest_category(
        self,
        title: str,
        description: str,
        length_mm: int = 0,
        width_mm: int = 0,
        height_mm: int = 0,
        top_k: int = 3,
    ) -> CategorySuggestionResult:
        pass

    @abstractmethod
    def observe_created_product(self, product: Product) -> None:
        pass
