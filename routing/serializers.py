from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Validates start and finish inputs (strings, coordinate lists, or lat/lon dicts)."""

    start = serializers.JSONField(
        help_text='Start location in USA (e.g. "New York, NY", address, or "lat,lon").'
    )
    finish = serializers.JSONField(
        help_text='Finish location in USA (e.g. "Los Angeles, CA", address, or "lat,lon").'
    )
    include_geojson = serializers.BooleanField(
        required=False,
        default=True,
        help_text='Whether to include the full GeoJSON FeatureCollection in the JSON response.',
    )
    stop_penalty = serializers.FloatField(
        required=False,
        default=None,
        allow_null=True,
        min_value=0.0,
        help_text=(
            'Optional per-stop convenience penalty in USD (default 0.0 for exact minimum fuel cost; '
            'e.g. 3.50 trades a few dollars for fewer highway stops).'
        ),
    )

    def validate_start(self, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            raise serializers.ValidationError('Start location cannot be empty.')
        return value

    def validate_finish(self, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            raise serializers.ValidationError('Finish location cannot be empty.')
        return value
