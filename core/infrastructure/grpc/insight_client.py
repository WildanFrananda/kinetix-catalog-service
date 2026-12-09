import logging
import os
import threading
from typing import Optional

import grpc
from insight.v1 import insight_pb2, insight_pb2_grpc

from core.domain.entities.product import Product
from core.domain.entities.product_insight import (
    CategoryCandidateSuggestion,
    CategorySuggestionResult,
    ShippingWeightSuggestion,
)
from core.domain.repositories.product_insight_port import ProductInsightPort
from core.infrastructure.grpc.mesh_channel import mesh_channel
from core.infrastructure.metrics import (
    INSIGHT_SHADOW_SCORES_TOTAL,
    GrpcClientMetricsInterceptor,
    declare_grpc_client_calls,
)
from core.infrastructure.observability import request_id_metadata
from core.infrastructure.resilience import CircuitBreaker, CircuitOpenError

logger = logging.getLogger(__name__)

METRICS_PEER = "kinetix-insight-service"
_INSIGHT_DEADLINE_SECONDS = 1.5

_SERVICE = insight_pb2.DESCRIPTOR.services_by_name["InsightService"]
declare_grpc_client_calls(
    METRICS_PEER,
    _SERVICE,
    ["EstimateShippingWeight", "SuggestCategory"],
)

_OUTCOME_MAP = {
    insight_pb2.SCORING_OUTCOME_SCORED: "scored",
    insight_pb2.SCORING_OUTCOME_UNSCORED: "unscored",
}

_REASON_MAP = {
    insight_pb2.UNSCORED_REASON_MODEL_UNAVAILABLE: "model_unavailable",
    insight_pb2.UNSCORED_REASON_EMPTY_INPUT: "empty_input",
}


class InsightGrpcClient(ProductInsightPort):
    def __init__(
        self,
        target_host: Optional[str] = None,
        pki_dir: Optional[str] = None,
        deadline_seconds: float = _INSIGHT_DEADLINE_SECONDS,
        async_shadow: bool = True,
    ) -> None:
        raw_target = (
            target_host
            if target_host is not None
            else os.environ.get("INSIGHT_GRPC_URL", "")
        )
        self._target_host: str = raw_target.strip()
        self._deadline_seconds: float = deadline_seconds
        self._async_shadow: bool = async_shadow
        self._channel: Optional[grpc.Channel] = None
        self._stub: Optional[insight_pb2_grpc.InsightServiceStub] = None
        self._breaker = CircuitBreaker("insight-product-scoring")

        if self._target_host:
            self._channel = grpc.intercept_channel(
                mesh_channel(self._target_host, directory=pki_dir),
                GrpcClientMetricsInterceptor(METRICS_PEER),
            )
            self._stub = insight_pb2_grpc.InsightServiceStub(self._channel)

    def estimate_shipping_weight(
        self,
        title: str,
        description: str,
        category_slug: str = "",
        length_mm: int = 0,
        width_mm: int = 0,
        height_mm: int = 0,
    ) -> ShippingWeightSuggestion:
        if self._stub is None:
            return ShippingWeightSuggestion.unscored("disabled")

        request = insight_pb2.EstimateShippingWeightRequest(
            title=title,
            description=description,
            category_slug=category_slug,
            length_mm=int(length_mm),
            width_mm=int(width_mm),
            height_mm=int(height_mm),
        )
        metadata = request_id_metadata()

        try:
            stub = self._stub
            response = self._breaker.call(
                lambda: stub.EstimateShippingWeight(
                    request,
                    timeout=self._deadline_seconds,
                    metadata=metadata,
                )
            )
        except CircuitOpenError:
            logger.debug("insight circuit is open; shipping weight estimate skipped")
            return ShippingWeightSuggestion.unscored("circuit_open")
        except grpc.RpcError as rpc_error:
            logger.warning(
                "insight EstimateShippingWeight failed (%s)",
                rpc_error.details(),
            )
            return ShippingWeightSuggestion.unscored("rpc_error")

        outcome = _OUTCOME_MAP.get(response.outcome, "unscored")
        reason = _REASON_MAP.get(response.unscored_reason, "unspecified")
        if outcome != "scored" or not response.HasField("estimate"):
            return ShippingWeightSuggestion(
                outcome="unscored",
                unscored_reason=reason,
                model_id=response.model_id,
                model_version=response.model_version,
            )

        return ShippingWeightSuggestion(
            outcome="scored",
            unscored_reason="",
            model_id=response.model_id,
            model_version=response.model_version,
            lower_grams=int(response.estimate.lower_grams),
            median_grams=int(response.estimate.median_grams),
            upper_grams=int(response.estimate.upper_grams),
            confidence=float(response.confidence),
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
        if self._stub is None:
            return CategorySuggestionResult.unscored("disabled")

        request = insight_pb2.SuggestCategoryRequest(
            title=title,
            description=description,
            length_mm=int(length_mm),
            width_mm=int(width_mm),
            height_mm=int(height_mm),
            top_k=int(top_k),
        )
        metadata = request_id_metadata()

        try:
            stub = self._stub
            response = self._breaker.call(
                lambda: stub.SuggestCategory(
                    request,
                    timeout=self._deadline_seconds,
                    metadata=metadata,
                )
            )
        except CircuitOpenError:
            logger.debug("insight circuit is open; category suggestion skipped")
            return CategorySuggestionResult.unscored("circuit_open")
        except grpc.RpcError as rpc_error:
            logger.warning(
                "insight SuggestCategory failed (%s)",
                rpc_error.details(),
            )
            return CategorySuggestionResult.unscored("rpc_error")

        outcome = _OUTCOME_MAP.get(response.outcome, "unscored")
        reason = _REASON_MAP.get(response.unscored_reason, "unspecified")
        if outcome != "scored":
            return CategorySuggestionResult(
                outcome="unscored",
                unscored_reason=reason,
                model_id=response.model_id,
                model_version=response.model_version,
            )

        candidates = tuple(
            CategoryCandidateSuggestion(
                category_slug=cand.category_slug,
                category_name=cand.category_name,
                probability=float(cand.probability),
            )
            for cand in response.suggestions
        )
        return CategorySuggestionResult(
            outcome="scored",
            unscored_reason="",
            model_id=response.model_id,
            model_version=response.model_version,
            suggestions=candidates,
        )

    def observe_created_product(self, product: Product) -> None:
        if self._stub is None:
            INSIGHT_SHADOW_SCORES_TOTAL.labels(model="shipping_weight", outcome="skipped").inc()
            INSIGHT_SHADOW_SCORES_TOTAL.labels(model="category_suggest", outcome="skipped").inc()
            return

        if self._async_shadow:
            worker = threading.Thread(
                target=self._run_shadow_observation,
                args=(product,),
                daemon=True,
            )
            worker.start()
            return

        self._run_shadow_observation(product)

    def _run_shadow_observation(self, product: Product) -> None:
        try:
            weight = self.estimate_shipping_weight(
                title=product.title,
                description=product.description,
                category_slug=product.category.slug,
            )
            weight_label = _shadow_outcome_label(weight.outcome, weight.unscored_reason)
            INSIGHT_SHADOW_SCORES_TOTAL.labels(
                model="shipping_weight",
                outcome=weight_label,
            ).inc()
            logger.info(
                "insight shadow shipping_weight sku=%s outcome=%s declared_grams=%s "
                "median_grams=%s interval=%s-%s model=%s:%s",
                product.sku,
                weight_label,
                product.weight_grams,
                weight.median_grams,
                weight.lower_grams,
                weight.upper_grams,
                weight.model_id,
                weight.model_version,
            )
        except Exception as exc:
            INSIGHT_SHADOW_SCORES_TOTAL.labels(model="shipping_weight", outcome="error").inc()
            logger.warning("insight shadow shipping_weight error for %s: %s", product.sku, exc)

        try:
            cat = self.suggest_category(
                title=product.title,
                description=product.description,
                top_k=3,
            )
            cat_label = _shadow_outcome_label(cat.outcome, cat.unscored_reason)
            INSIGHT_SHADOW_SCORES_TOTAL.labels(
                model="category_suggest",
                outcome=cat_label,
            ).inc()
            top1 = cat.suggestions[0].category_slug if cat.suggestions else ""
            top1_prob = cat.suggestions[0].probability if cat.suggestions else 0.0
            logger.info(
                "insight shadow category_suggest sku=%s outcome=%s declared_slug=%s "
                "suggested_top1=%s prob=%.4f model=%s:%s",
                product.sku,
                cat_label,
                product.category.slug,
                top1,
                top1_prob,
                cat.model_id,
                cat.model_version,
            )
        except Exception as exc:
            INSIGHT_SHADOW_SCORES_TOTAL.labels(model="category_suggest", outcome="error").inc()
            logger.warning("insight shadow category_suggest error for %s: %s", product.sku, exc)


def _shadow_outcome_label(outcome: str, reason: str) -> str:
    if outcome == "scored":
        return "scored"
    if reason in ("rpc_error", "circuit_open"):
        return "error"
    return "unscored"
