from django.urls import path

from . import views

app_name = "registry"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("b/<str:box_id>/", views.scan, name="scan"),
    path("b/<str:box_id>/log/", views.log_movement, name="log_movement"),
    path("labels/", views.labels, name="labels"),
    path("seal/<str:code>/", views.seal, name="seal"),
    path("disposal/", views.disposal_report, name="disposal"),
    path("series-inventory/", views.series_inventory, name="series_inventory"),
]
