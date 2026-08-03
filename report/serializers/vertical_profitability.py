from rest_framework import serializers


class VerticalProfitabilityProjectSerializer(serializers.Serializer):
    project_id = serializers.IntegerField()
    project_name = serializers.CharField()
    vertical = serializers.CharField()
    tracked_hours = serializers.DecimalField(max_digits=16, decimal_places=3)
    revenue = serializers.DecimalField(max_digits=16, decimal_places=3)
    product_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    service_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    shipping_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    labor_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    total_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    gross_profit = serializers.DecimalField(max_digits=16, decimal_places=3)
    net_profit = serializers.DecimalField(max_digits=16, decimal_places=3)
    gross_margin_percent = serializers.DecimalField(
        max_digits=16, decimal_places=3, allow_null=True
    )
    net_margin_percent = serializers.DecimalField(
        max_digits=16, decimal_places=3, allow_null=True
    )


class VerticalProfitabilityReportSerializer(serializers.Serializer):
    vertical = serializers.CharField()
    name = serializers.CharField()
    tracked_hours = serializers.DecimalField(max_digits=16, decimal_places=3)
    revenue = serializers.DecimalField(max_digits=16, decimal_places=3)
    product_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    service_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    shipping_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    labor_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    total_costs = serializers.DecimalField(max_digits=16, decimal_places=3)
    gross_profit = serializers.DecimalField(max_digits=16, decimal_places=3)
    net_profit = serializers.DecimalField(max_digits=16, decimal_places=3)
    gross_margin_percent = serializers.DecimalField(
        max_digits=16, decimal_places=3, allow_null=True
    )
    net_margin_percent = serializers.DecimalField(
        max_digits=16, decimal_places=3, allow_null=True
    )
    projects = VerticalProfitabilityProjectSerializer(many=True)
