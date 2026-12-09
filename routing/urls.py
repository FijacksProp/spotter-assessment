from django.urls import path

from .views import HealthCheckView, RouteMapView, RoutePlanAPIView


urlpatterns = [
    path('health/', HealthCheckView.as_view(), name='health-check'),
    path('route/', RoutePlanAPIView.as_view(), name='route-plan'),
    path('route/map/', RouteMapView.as_view(), name='route-map-query'),
    path('map/<str:route_id>/', RouteMapView.as_view(), name='route-map'),
]
