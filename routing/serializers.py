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

    def validate_start(self, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            raise serializers.ValidationError('Start location cannot be empty.')
        return value

    def validate_finish(self, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            raise serializers.ValidationError('Finish location cannot be empty.')
        return value
