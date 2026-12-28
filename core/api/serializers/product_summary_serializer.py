from typing import Dict
from rest_framework import serializers

class ProductSummarySerializer(serializers.Serializer[Dict[str, object]]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    title = serializers.CharField()
    category = serializers.CharField()
    category_slug = serializers.CharField()
    price = serializers.DecimalField(max_digits=12, decimal_places=2)
    currency = serializers.CharField()
    image_url = serializers.URLField()
    merchant_principal_id = serializers.CharField()
    merchant_store_name = serializers.CharField(allow_null=True)
    weight_grams = serializers.IntegerField(allow_null=True)
    available_stock = serializers.IntegerField(allow_null=True)
    is_in_stock = serializers.BooleanField(allow_null=True)
    stock_status = serializers.CharField()
