"""
Rutas del proceso de revisión y arbitraje, bajo el prefijo /api/revisiones/.

Cada historia agrega aquí su ruta, sin tocar config/urls.py:
  - HU-25: asignar-automatico/   (asignación automática de jurados)
  - HU-27: mis-asignaciones/     (bandeja del jurado) y <id>/ (una revisión)
  - HU-28: <id>/evaluar/         (registro de la evaluación)
"""

from django.urls import path

from .views import (
    AsignacionAutomaticaView,
    EvaluarNoSeleccionadosView,
    MisAsignacionesView,
    RegistrarEvaluacionView,
    RevisionDetalleView,
)

app_name = "revisiones"

urlpatterns = [
    # POST /api/revisiones/asignar-automatico/   (HU-25)
    path("asignar-automatico/", AsignacionAutomaticaView.as_view(), name="asignar-automatico"),

    # GET /api/revisiones/mis-asignaciones/   (HU-27) Bandeja del jurado.
    path("mis-asignaciones/", MisAsignacionesView.as_view(), name="mis-asignaciones"),

    # GET /api/revisiones/{id}/   (HU-27 y HU-28) Una revisión del jurado.
    path("<int:pk>/", RevisionDetalleView.as_view(), name="detalle"),

    # POST /api/revisiones/{id}/evaluar/   (HU-28) El jurado entrega su evaluación.
    path("<int:pk>/evaluar/", RegistrarEvaluacionView.as_view(), name="evaluar"),

    # POST /api/revisiones/evaluar-no-seleccionados/   (HU-34) Cierre por plazo vencido o >=2 avales denegados.
    path("evaluar-no-seleccionados/", EvaluarNoSeleccionadosView.as_view(), name="evaluar-no-seleccionados"),
]