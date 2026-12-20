"""
Rutas de los dashboards. Se montan bajo /api/dashboard/ en config/urls.py.

  - HU-41: admin/   (Administrador)
"""

from django.urls import path
from .views import DashboardAdminView, DashboardAutorView

app_name = "dashboard"

urlpatterns = [
    # GET /api/dashboard/admin/   (HU-41) Indicadores del Administrador.
    path("admin/", DashboardAdminView.as_view(), name="admin"),
    # GET /api/dashboard/autor/ (HU-43)
    path ("dashboard/autor/", DashboardAutorView.as_view(), name="autor"),
]