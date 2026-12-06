from django.conf import settings
from rest_framework import serializers

# Letters (any script), digits, whitespace and the punctuation real addresses
# use: "St. Louis, MO", "Coeur d'Alene, ID", "123 Main St #4, Winston-Salem, NC".
# Requires at least one letter or digit; rejects control characters and markup.
ADDRESS_PATTERN = r"^(?=.*[^\W_])[\w .,'#&()/-]+$"


def _address_field(label: str) -> serializers.RegexField:
    return serializers.RegexField(
        ADDRESS_PATTERN,
        min_length=2,
        max_length=200,
        error_messages={'invalid': f'Enter a valid US {label}, e.g. "Chicago, IL".'},
    )


class RouteRequestSerializer(serializers.Serializer):
    origin      = _address_field('origin')
    destination = _address_field('destination')
    start_fuel_gallons = serializers.FloatField(
        required=False, default=0.0, min_value=0.0,
        help_text='Fuel in the tank at departure. 0 (default) = empty, so the total covers all trip fuel.',
    )
    stop_penalty_usd = serializers.FloatField(
        required=False, min_value=0.0, max_value=100.0,
        help_text='Skip a stop unless it saves at least this much (default from settings, 0 = strictly cheapest).',
    )

    def validate_start_fuel_gallons(self, value):
        tank = settings.VEHICLE_RANGE_MILES / settings.VEHICLE_MPG
        if value > tank:
            raise serializers.ValidationError(f'The tank holds at most {tank:g} gallons.')
        return value

    def validate(self, attrs):
        if attrs['origin'].casefold() == attrs['destination'].casefold():
            raise serializers.ValidationError(
                {'destination': 'Destination must be different from origin.'}
            )
        return attrs


class FuelStopSerializer(serializers.Serializer):
    name                 = serializers.CharField()
    address              = serializers.CharField()
    lat                  = serializers.FloatField()
    lon                  = serializers.FloatField()
    price_per_gallon     = serializers.FloatField()
    gallons              = serializers.FloatField()
    cost                 = serializers.FloatField()
    mile_marker          = serializers.FloatField()
    miles_from_last_stop = serializers.FloatField()
    fuel_on_arrival_gallons   = serializers.FloatField()
    distance_from_route_miles = serializers.FloatField()


class RangeWarningSerializer(serializers.Serializer):
    from_mile = serializers.FloatField()
    to_mile   = serializers.FloatField()
    message   = serializers.CharField()


class AssumptionsSerializer(serializers.Serializer):
    mpg                = serializers.FloatField()
    range_miles        = serializers.FloatField()
    tank_gallons       = serializers.FloatField()
    start_fuel_gallons = serializers.FloatField()
    detour_miles       = serializers.FloatField()


class MetaSerializer(serializers.Serializer):
    external_api_calls  = serializers.IntegerField(help_text='HTTP calls made to ORS for this request.')
    cached              = serializers.BooleanField()
    stations_considered = serializers.IntegerField()
    compute_ms          = serializers.FloatField()


class RouteResponseSerializer(serializers.Serializer):
    fuel_stops           = FuelStopSerializer(many=True)
    total_fuel_cost      = serializers.FloatField()
    total_gallons        = serializers.FloatField()
    total_distance_miles = serializers.FloatField()
    duration_hours       = serializers.FloatField(allow_null=True)
    route_geojson        = serializers.DictField(help_text='Route line, origin, destination and fuel stops.')
    google_maps_url      = serializers.CharField()
    map_url              = serializers.CharField(help_text='Interactive map page for this plan.')
    warnings             = RangeWarningSerializer(many=True)
    notes                = serializers.ListField(child=serializers.CharField())
    assumptions          = AssumptionsSerializer()
    meta                 = MetaSerializer()


class HealthResponseSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=['ok', 'degraded'])
    cache  = serializers.ChoiceField(choices=['ok', 'unreachable'])
