"""
Filtros de los listados de artículos.

Se aplican con parámetros en la URL y se combinan con la paginación:

    /api/articulos/mis-articulos/?estado=POSTULADO&linea_tematica=1&page=2

  - ArticuloFilter (HU-17): filtros por estado y línea temática.
  - ArticuloCatalogoFilter (HU-18): agrega el filtro por autor para el catálogo
    del Comité y el Administrador. La búsqueda por texto (?search=) la hace
    SearchFilter, configurado en la vista.
  - OrdenEstable (HU-18): el orden con ?ordering=, con desempate por id y
    400 si se pide un campo que no existe.
"""

import django_filters
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter

from core.models import LineaTematica
from usuarios.models import Usuario

from .models import Articulo


class ArticuloFilter(django_filters.FilterSet):
    """
    Filtros exactos de los artículos (HU-17, criterio 3).

    Parámetros:
      - estado:         POSTULADO, EN_REVISION, APROBADO, RECHAZADO o DESHABILITADO.
      - linea_tematica: id de una línea temática (ver GET /api/lineas-tematicas/).

    Un valor que no existe (por ejemplo ?estado=INVENTADO o un id de línea
    inexistente) responde 400 en lugar de una lista vacía, para que el
    front-end detecte el error de inmediato. Es la misma regla de la HU-09.
    """

    # ChoiceFilter solo acepta los valores de la lista; cualquier otro -> 400.
    estado = django_filters.ChoiceFilter(choices=Articulo.Estado.choices)

    # ModelChoiceFilter verifica que la línea temática exista; si no -> 400.
    linea_tematica = django_filters.ModelChoiceFilter(queryset=LineaTematica.objects.all())

    class Meta:
        model = Articulo
        fields = ["estado", "linea_tematica"]


class ArticuloCatalogoFilter(ArticuloFilter):
    """
    Filtros del catálogo de artículos (HU-18.2).

    Hereda estado y línea temática de ArticuloFilter, y agrega:
      - autor: id del autor responsable (por ejemplo, desde el directorio HU-08).

    Igual que los demás filtros, un autor que no existe responde 400.
    """

    autor = django_filters.ModelChoiceFilter(
        field_name="autor_responsable", queryset=Usuario.objects.all()
    )

    class Meta(ArticuloFilter.Meta):
        fields = ArticuloFilter.Meta.fields + ["autor"]


class OrdenEstable(OrderingFilter):
    """
    Orden del catálogo con ?ordering= (HU-18).

    Ejemplos:
        ?ordering=titulo             A -> Z
        ?ordering=-fecha_postulacion  del más reciente al más antiguo (por defecto)
        ?ordering=estado,titulo       por estado y, dentro de cada uno, por título

    Se diferencia de OrderingFilter de DRF en dos cosas:
      1. Un campo que no está permitido responde 400 con las opciones, en
         lugar de ignorarse en silencio. Es la misma regla de los filtros
         (HU-09 y HU-17): el front-end detecta el error de inmediato.
      2. Siempre desempata por id. Si dos artículos tienen el mismo título,
         su orden queda fijo y la paginación no repite ni pierde filas
         entre una página y la siguiente.
    """

    def get_ordering(self, request, queryset, view):
        parametro = request.query_params.get(self.ordering_param)
        if parametro:
            campos = [campo.strip() for campo in parametro.split(",") if campo.strip()]
            validos = self.remove_invalid_fields(queryset, campos, view, request)
            invalidos = [campo for campo in campos if campo not in validos]
            if invalidos or not campos:
                opciones = ", ".join(view.ordering_fields)
                raise ValidationError({
                    self.ordering_param: [
                        f"No se puede ordenar por: {', '.join(invalidos) or parametro}. "
                        f"Opciones: {opciones} (con «-» delante para orden descendente)."
                    ]
                })
            orden = validos
        else:
            orden = list(self.get_default_ordering(view) or [])

        # Desempate por id, salvo que ya se haya pedido.
        if orden and not any(campo.lstrip("-") == "id" for campo in orden):
            orden.append("-id")
        return orden