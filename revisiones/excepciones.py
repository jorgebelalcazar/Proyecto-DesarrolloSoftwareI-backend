"""
Errores propios del proceso de revisión y arbitraje.

En DRF, una excepción que hereda de APIException se convierte automáticamente
en una respuesta HTTP con su código de estado y su mensaje: {"detail": "..."}.
"""

from rest_framework import status
from rest_framework.exceptions import APIException


class AsignacionNoDisponible(APIException):
    """
    La asignación automática de jurados no se puede ejecutar ahora. Responde 400 (HU-25).

    Casos: no hay una edición vigente, la postulación sigue abierta o ya
    venció el plazo de revisión. La vista indica el mensaje de cada caso.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "La asignación automática de jurados no está disponible."
    default_code = "asignacion_no_disponible"