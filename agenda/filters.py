"""
Filtros de la agenda general (HU-39).

Se aplican con parámetros en la URL y se pueden combinar:

    /api/agenda/?dia=2027-05-17&sala=3&linea_tematica=1

Igual que en el resto del proyecto (HU-09 y HU-17), un valor que no existe
(una fecha mal escrita, una sala o una línea inexistente) responde 400 en
lugar de una lista vacía, para que el front-end detecte el error de inmediato.
"""

import django_filters

from core.models import LineaTematica

from .models import Sala, Sesion


class AgendaFilter(django_filters.FilterSet):
    """
    Filtros de las sesiones de la agenda (HU-39, criterio 2).

    Parámetros:
      - dia:            fecha de la pestaña, "2027-05-17".
      - sala:           id de una sala (ver "salas" en la misma respuesta).
      - linea_tematica: id de una de las 5 líneas temáticas.

    La línea temática se filtra por la de la sesión: es la que da el color de
    la tarjeta en la agenda.
    """

    dia = django_filters.DateFilter(field_name="fecha")
    sala = django_filters.ModelChoiceFilter(queryset=Sala.objects.all())
    linea_tematica = django_filters.ModelChoiceFilter(queryset=LineaTematica.objects.all())

    class Meta:
        model = Sesion
        fields = ["dia", "sala", "linea_tematica"]