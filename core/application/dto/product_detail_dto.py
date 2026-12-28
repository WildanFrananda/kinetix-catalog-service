from dataclasses import dataclass
from decimal import Decimal
from typing import Optional
from core.application.dto.warehouse_stock_dto import WarehouseStockDTO

@dataclass(frozen=True)
class ProductDetailDTO:
    id: int
    sku: str
    title: str
    description: str
    category: str
    category_slug: str
    price: Decimal
    currency: str
    image_url: str
    merchant_principal_id: str
    merchant_store_name: Optional[str]
    weight_grams: Optional[int]
    warehouse_stock: WarehouseStockDTO
