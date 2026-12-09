import json

from django.core.cache import cache
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.models import FuelStation, USCity
from routing.serializers import RouteRequestSerializer
from routing.services.geocoder import LocationValidationError
from routing.services.optimizer import NoFeasibleFuelPlanError
from routing.services.osrm_client import RoutingServiceError
from routing.services.planner import plan_fuel_optimized_route


class HealthCheckView(APIView):
    """Lightweight health check reporting loaded station and city counts."""

    def get(self, request):
        return Response(
            {
                'status': 'ok',
                'fuel_stations_loaded': FuelStation.objects.count(),
                'us_cities_loaded': USCity.objects.count(),
            }
        )


class RoutePlanAPIView(APIView):
    """Compute a fuel-optimized US driving route with 500-mile range and 10 MPG assumptions."""

    def get(self, request):
        data = {
            'start': request.query_params.get('start'),
            'finish': request.query_params.get('finish'),
            'include_geojson': request.query_params.get('include_geojson', 'true'),
        }
        if 'stop_penalty' in request.query_params:
            data['stop_penalty'] = request.query_params.get('stop_penalty')
        return self._handle_request(request, data)

    def post(self, request):
        return self._handle_request(request, request.data)

    def _handle_request(self, request, raw_data):
        serializer = RouteRequestSerializer(data=raw_data)
        if not serializer.is_valid():
            return Response(
                {'error': 'Invalid request parameters.', 'details': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        start = serializer.validated_data['start']
        finish = serializer.validated_data['finish']
        include_geojson = serializer.validated_data.get('include_geojson', True)
        stop_penalty = serializer.validated_data.get('stop_penalty')

        try:
            result = plan_fuel_optimized_route(
                start_input=start,
                finish_input=finish,
                stop_penalty=stop_penalty,
            )
        except LocationValidationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except NoFeasibleFuelPlanError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        except RoutingServiceError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        map_url = request.build_absolute_uri(
            reverse('route-map', kwargs={'route_id': result['route_id']})
        )
        response_payload = dict(result)
        response_payload['map_url'] = map_url
        if not include_geojson:
            response_payload.pop('map_geojson', None)

        return Response(response_payload, status=status.HTTP_200_OK)


class RouteMapView(View):
    """Render an interactive Leaflet.js map of the planned route and optimal fuel stops."""

    def get(self, request, route_id=None):
        result = None
        if route_id:
            result = cache.get(f'route_map:{route_id}')

        if result is None:
            start = request.GET.get('start')
            finish = request.GET.get('finish')
            stop_penalty_raw = request.GET.get('stop_penalty')
            stop_penalty = float(stop_penalty_raw) if stop_penalty_raw is not None else None
            if start and finish:
                try:
                    result = plan_fuel_optimized_route(
                        start_input=start,
                        finish_input=finish,
                        stop_penalty=stop_penalty,
                    )
                except (LocationValidationError, NoFeasibleFuelPlanError, RoutingServiceError) as exc:
                    return render(
                        request,
                        'routing/map.html',
                        {'error': str(exc)},
                        status=400,
                    )

        if result is None:
            raise Http404(
                'Route map expired or not found. Call /api/route/ first or pass ?start=...&finish=...'
            )

        return render(
            request,
            'routing/map.html',
            {
                'result': result,
                'geojson_json': json.dumps(result['map_geojson']),
            },
        )
