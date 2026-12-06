from django.urls import path

from .views import HealthView, RouteView, route_map

urlpatterns = [
    path('health/', HealthView.as_view(), name='health'),
    path('route/',  RouteView.as_view(),  name='route'),
    path('route/map/', route_map,         name='route-map'),
]
