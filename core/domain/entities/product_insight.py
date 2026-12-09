from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class ShippingWeightSuggestion:
    outcome: str
    unscored_reason: str
    model_id: str = ""
    model_version: str = ""
    lower_grams: Optional[int] = None
    median_grams: Optional[int] = None
    upper_grams: Optional[int] = None
    confidence: float = 0.0

    @classmethod
    def unscored(cls, reason: str) -> "ShippingWeightSuggestion":
        return cls(outcome="unscored", unscored_reason=reason)


@dataclass(frozen=True)
class CategoryCandidateSuggestion:
    category_slug: str
    category_name: str
    probability: float


@dataclass(frozen=True)
class CategorySuggestionResult:
    outcome: str
    unscored_reason: str
    model_id: str = ""
    model_version: str = ""
    suggestions: Tuple[CategoryCandidateSuggestion, ...] = ()

    @classmethod
    def unscored(cls, reason: str) -> "CategorySuggestionResult":
        return cls(outcome="unscored", unscored_reason=reason)


@dataclass(frozen=True)
class ProductMetadataSuggestion:
    weight: ShippingWeightSuggestion
    category: CategorySuggestionResult
