"""
Filtros de la bandeja del jurado (HU-27).

Se aplican con parámetros en la URL y se combinan con la paginación:

    /api/revisiones/mis-asignaciones/?estado=PENDIENTE&page=2

Son las pestañas "Pendiente" y "Completada" de la bandeja (HU-27.2a).
"""

import django_filters

from .models import Revision


class RevisionFilter(django_filters.FilterSet):
    """
    Filtro por estado de la revisión del jurado.

    Parámetros:
      - estado: PENDIENTE o COMPLETADA.

    Un valor que no existe (por ejemplo ?estado=EVALUADO) responde 400 en
    lugar de una lista vacía, igual que los filtros de artículos (HU-17).
    """

    estado = django_filters.ChoiceFilter(choices=Revision.Estado.choices)

    class Meta:
        model = Revision
        fields = ["estado"]