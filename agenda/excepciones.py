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


class ConflictoAgenda(APIException):
    """
    La reasignación solicitada genera un choque o un horario inválido. Responde 400 (HU-37).

    Casos: sala y bloque ocupados, mismo autor o coautor en salas paralelas,
    fecha fuera de los días hábiles del evento, horario fuera de la jornada o
    que invade el almuerzo, o sala/sesión perteneciente a otra edición.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "La reasignación genera un conflicto en la agenda."
    default_code = "conflicto_agenda"

class AgendaNoGenerable(APIException):
    """
    No se puede generar la propuesta de agenda. Responde 400 (HU-36).

    Casos: la agenda ya está publicada (HU-38), la edición no tiene salas
    (HU-35) o la jornada no deja días hábiles ni franjas.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "No se puede generar la propuesta de agenda."
    default_code = "agenda_no_generable"


class AgendaNoPublicable(Exception):
    """
    No se puede publicar la agenda (HU-38). La vista responde 400.

    Casos: no hay sesiones programadas, la agenda ya está publicada, quedan en
    la agenda artículos que perdieron el aval, o hay artículos con aval sin
    horario y el comité no confirmó que publica de todos modos.

    No hereda de APIException a propósito: con un dict como detalle, DRF
    convertiría los números (articulo_id) en texto. La vista arma la
    respuesta: {"detail": mensaje, **datos}.
    """

    def __init__(self, mensaje, **datos):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.datos = datos