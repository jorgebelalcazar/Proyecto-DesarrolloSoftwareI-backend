"""
Rutas de los dashboards. Se montan bajo /api/dashboard/ en config/urls.py.

  - HU-41: admin/   (Administrador)
  - HU-42: comite/  (Comité Científico)
  - HU-43: autor/   (Autor)
"""

from django.urls import path

from .views import DashboardAdminView, DashboardAutorView, DashboardComiteView

app_name = "dashboard"

urlpatterns = [
    # GET /api/dashboard/admin/   (HU-41) Indicadores del Administrador.
    path("admin/", DashboardAdminView.as_view(), name="admin"),

    # GET /api/dashboard/comite/   (HU-42) Indicadores del Comité Científico.
    path("comite/", DashboardComiteView.as_view(), name="comite"),

    # GET /api/dashboard/autor/    (HU-43) Indicadores del Autor.
    path("autor/", DashboardAutorView.as_view(), name="autor"),
]