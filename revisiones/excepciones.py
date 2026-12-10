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


class JuradosInvalidos(APIException):
    """
    Los jurados enviados para un artículo no cumplen las reglas. Responde 400 (HU-26).

    Casos: un usuario no existe, está desactivado o no es del Comité; tiene
    conflicto de interés con el artículo; o se intenta retirar a un jurado
    que ya entregó su evaluación. La vista indica el mensaje de cada caso.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "Los jurados enviados no son válidos para este artículo."
    default_code = "jurados_invalidos"



class EvaluacionNoDisponible(APIException):
    """
    La revisión no se puede evaluar en este momento. Responde 400 (HU-28.1a).

    Casos: el plazo de revisión ya venció, la revisión ya fue completada
    o el artículo no está en estado EN_REVISION.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "Esta revisión no se encuentra disponible para evaluación."
    default_code = "evaluacion_no_disponible"


class EvaluacionInvalida(APIException):
    """
    Los puntajes de la rúbrica no cumplen las reglas. Responde 400 (HU-28.1b).

    Casos: faltan criterios de la rúbrica de la conferencia, se envían
    criterios de otra edición o algún puntaje supera el máximo permitido.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "Los datos de la evaluación no son válidos."
    default_code = "evaluacion_invalida"

class AvalNoDisponible(APIException):
    """
    El artículo no admite el aval en este momento. Responde 400 (HU-31 y HU-33).

    Casos: el artículo no está en el estado de la fase (por ejemplo, un
    artículo RECHAZADO no recibe aval de presentación), la fase ya terminó
    porque 2 jurados decidieron, falta el PDF que se debe revisar, o el
    jurado ya registró su aval de esa fase.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "El artículo no admite avales en este momento."
    default_code = "aval_no_disponible"

class EvaluacionNoSeleccionadoNoDisponible(APIException):
    """
    La evaluación de artículos no seleccionados no se puede ejecutar. Responde 400 (HU-34).

    Casos: no hay una edición vigente de la conferencia o el identificador del
    artículo enviado no tiene un formato válido.
    """

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "No se puede ejecutar la evaluación de artículos no seleccionados."
    default_code = "evaluacion_no_seleccionado_no_disponible"