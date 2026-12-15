"""
Errores propios del dominio de la agenda.

En DRF, una excepción que hereda de APIException se convierte automáticamente
en una respuesta HTTP con su código de estado y su mensaje: {"detail": "..."}.
"""

from rest_framework import status
from rest_framework.exceptions import APIException


class SinEdicionVigente(APIException):
    """
    No hay una edición vigente de la conferencia a la cual asignar la sala. Responde 400 (HU-35).

    El comité primero configura la edición (HU-13) y después sus salas.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "No hay una edición de la conferencia vigente. Configúrela antes de crear salas."
    default_code = "sin_edicion_vigente"