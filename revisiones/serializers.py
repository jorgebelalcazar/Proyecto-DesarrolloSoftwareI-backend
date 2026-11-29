"""
Serializadores del proceso de revisión y arbitraje.

Solo validan la FORMA de los datos que llegan. Las reglas que necesitan
consultar la base de datos (rol, conflicto de interés, evaluaciones ya
entregadas) están en asignacion.py, dentro de la transacción.
"""

from rest_framework import serializers

from .reglas import JURADOS_POR_ARTICULO


class AsignacionManualSerializer(serializers.Serializer):
    """
    Jurados que el Comité elige para un artículo (HU-26).

    Entrada (JSON): {"evaluadores": [4, 9, 12]}, exactamente 3 ids distintos.
    Los errores quedan en el campo "evaluadores":
        {"evaluadores": ["Debe enviar exactamente 3 jurados."]}
    """

    evaluadores = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        error_messages={"not_a_list": "Debe enviar una lista con los ids de los jurados."},
    )

    def validate_evaluadores(self, ids):
        if len(ids) != JURADOS_POR_ARTICULO:
            raise serializers.ValidationError(
                f"Debe enviar exactamente {JURADOS_POR_ARTICULO} jurados."
            )
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError("Los jurados deben ser personas distintas.")
        return ids