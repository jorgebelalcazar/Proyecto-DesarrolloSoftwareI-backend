"""
Rutas de la agenda del evento. Se montan bajo /api/ en config/urls.py.

Cada historia agrega aquí su ruta, sin tocar config/urls.py:
  - HU-35: salas/ y salas/<id>/                       (salas del evento)
  - HU-36: agenda/generar-ia/                          (propuesta en borrador)
  - HU-37: agenda/sesiones/<id>/ y agenda/presentaciones/<id>/ (edición manual)
  - HU-38: agenda/publicar/                            (revisar y publicar)
  - HU-39: agenda/
  - HU-40: agenda/presentaciones/<id>/ con GET         (ficha pública de la ponencia)                                     (agenda general con filtros)
"""

from django.urls import path

from .views import (
    AgendaGeneralView,
    GenerarAgendaIAView,
    PresentacionEditarView,
    PublicarAgendaView,
    SalaDetalleView,
    SalasView,
    SesionEditarView,
)

app_name = "agenda"

urlpatterns = [
    # GET y POST /api/salas/   (HU-35) Salas de la edición.
    path("salas/", SalasView.as_view(), name="salas"),

    # GET, PUT y PATCH /api/salas/{id}/   (HU-35) Una sala.
    path("salas/<int:pk>/", SalaDetalleView.as_view(), name="sala-detalle"),

    # POST /api/agenda/generar-ia/   (HU-36) Propuesta de agenda en borrador.
    path("agenda/generar-ia/", GenerarAgendaIAView.as_view(), name="agenda-generar-ia"),

    # GET, PUT y PATCH /api/agenda/sesiones/{id}/   (HU-37) Edición manual de una sesión.
    path("agenda/sesiones/<int:pk>/", SesionEditarView.as_view(), name="sesion-detalle"),

    # GET /api/agenda/presentaciones/{id}/   (HU-40) Ficha pública de la ponencia.
    # PUT y PATCH en la misma ruta           (HU-37) Edición manual del Comité.
    path("agenda/presentaciones/<int:pk>/", PresentacionEditarView.as_view(), name="presentacion-detalle"),
    
    # GET y PATCH /api/agenda/publicar/   (HU-38) Revisar y publicar la agenda.
    path("agenda/publicar/", PublicarAgendaView.as_view(), name="agenda-publicar"),
    
    # GET /api/agenda/   (HU-39) Agenda general de lunes a viernes, con filtros.
    path("agenda/", AgendaGeneralView.as_view(), name="agenda-general"),
]