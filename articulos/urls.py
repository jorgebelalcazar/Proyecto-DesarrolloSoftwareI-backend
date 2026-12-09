"""
Rutas del dominio de artículos. Se montan bajo /api/articulos/ en config/urls.py.
"""

from django.urls import path

from revisiones.views import AvalPresentacionView, AvalPublicacionView, JuradosArticuloView

from .views import (
    ArticuloDetalleView,
    ArticulosView,
    CoautoresArticuloView,
    DeshabilitarArticuloView,
    MisArticulosView,
    VersionCorregidaView,
    VersionesArticuloView,
    VersionFinalView,
)

app_name = "articulos"

urlpatterns = [
    # GET y POST /api/articulos/   (HU-18 y HU-14) Catálogo para Admin y Comité;
    # postulación para el Autor.
    path("", ArticulosView.as_view(), name="lista"),

    # GET /api/articulos/mis-articulos/   (HU-17) Artículos del autor del token.
    path("mis-articulos/", MisArticulosView.as_view(), name="mis-articulos"),

    # GET, PUT y PATCH /api/articulos/{id}/   (HU-19 y HU-20) Ficha y modificación.
    path("<int:pk>/", ArticuloDetalleView.as_view(), name="detalle"),

    # GET y PUT /api/articulos/{id}/coautores/   (HU-15) Coautores del artículo.
    path("<int:pk>/coautores/", CoautoresArticuloView.as_view(), name="coautores"),

    # GET y POST /api/articulos/{id}/versiones/   (HU-24, HU-16 y HU-23)
    # Historial de versiones del PDF; carga del PDF inicial y sus reemplazos.
    path("<int:pk>/versiones/", VersionesArticuloView.as_view(), name="versiones"),

    # POST /api/articulos/{id}/version-corregida/ (HU-30).
    path(
        "<int:pk>/version-corregida/",
        VersionCorregidaView.as_view(),
        name="version-corregida",
    ),

    # POST /api/articulos/{id}/version-final/ (HU-32).
    path("<int:pk>/version-final/", VersionFinalView.as_view(), name="version-final"),

    # PATCH /api/articulos/{id}/deshabilitar/   (HU-21) Retiro por el comité.
    path("<int:pk>/deshabilitar/", DeshabilitarArticuloView.as_view(), name="deshabilitar"),

    # GET y PUT /api/articulos/{id}/evaluadores/   (HU-26) Jurados del artículo.
    # La vista está en la app revisiones, que tiene las reglas de asignación.
    path("<int:pk>/evaluadores/", JuradosArticuloView.as_view(), name="evaluadores"),

    # GET y POST /api/articulos/{id}/aval-presentacion/   (HU-31) Aval de presentación.
    # GET y POST /api/articulos/{id}/aval-publicacion/    (HU-33) Aval de publicación.
    # Las vistas están en la app revisiones: solo los 3 jurados del artículo
    # revisan los documentos y avalan.
    path("<int:pk>/aval-presentacion/", AvalPresentacionView.as_view(), name="aval-presentacion"),
    path("<int:pk>/aval-publicacion/", AvalPublicacionView.as_view(), name="aval-publicacion"),
]