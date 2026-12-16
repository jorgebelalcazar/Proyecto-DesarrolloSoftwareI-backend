"""
Registro de la agenda en el panel de administración.

Si una sala queda con un nombre repetido en su edición o con capacidad 0,
las restricciones de la base de datos (Meta.constraints) lo impiden.
"""

from django.contrib import admin

from .models import Sala


@admin.register(Sala)
class SalaAdmin(admin.ModelAdmin):
    # Columnas de la lista de salas.
    list_display = ("nombre", "conferencia", "capacidad", "enlace_virtual")

    # Filtro por edición y buscador por nombre.
    list_filter = ("conferencia",)
    search_fields = ("nombre",)