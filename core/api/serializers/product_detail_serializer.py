from typing import Dict
from rest_framework import serializers
from core.api.serializers.warehouse_stock_serializer import WarehouseStockSerializer

class ProductDetailSerializer(serializers.Serializer[Dict[str, object]]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    title = serializers.CharField()
    description = serializers.CharField()
    category = serializers.CharField()
    category_slug = serializers.CharField()
    price = serializers.DecimalField(max_digits=12, decimal_places=2)
    currency = serializers.CharField()
    image_url = serializers.URLField()
    merchant_principal_id = serializers.CharField()
    merchant_store_name = serializers.CharField(allow_null=True)
    weight_grams = serializers.IntegerField(allow_null=True)
    warehouse_stock = WarehouseStockSerializer()
