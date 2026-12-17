"""
Rutas de la agenda del evento. Se montan bajo /api/ en config/urls.py.

Cada historia agrega aquí su ruta, sin tocar config/urls.py:
  - HU-35: salas/ y salas/<id>/   (salas del evento)
"""

from django.urls import path

from .views import (
    SalaDetalleView,
    SalasView,
    GenerarAgendaIAView,
    PresentacionEditarView,
    SesionEditarView,
)

app_name = "agenda"

urlpatterns = [
    # GET y POST /api/salas/   (HU-35) Salas de la edición.
    path("salas/", SalasView.as_view(), name="salas"),

    # GET, PUT y PATCH /api/salas/{id}/   (HU-35) Una sala.
    path("salas/<int:pk>/", SalaDetalleView.as_view(), name="sala-detalle"),
    
    # PATCH /agenda/generar-ia/ (HU-36) Generación IA
    path("agenda/generar-ia/", GenerarAgendaIAView.as_view(), name="agenda-generar-ia"),

    # GET, PUT y PATCH /api/agenda/sesiones/{id}/   (HU-37) Edición manual de una sesión.
    path("agenda/sesiones/<int:pk>/", SesionEditarView.as_view(), name="sesion-detalle"),

    # GET, PUT y PATCH /api/agenda/presentaciones/{id}/   (HU-37) Edición manual de una presentación.
    path("agenda/presentaciones/<int:pk>/", PresentacionEditarView.as_view(), name="presentacion-detalle"),
]