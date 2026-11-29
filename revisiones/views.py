"""
Vistas (endpoints) del proceso de revisión y arbitraje.

Cada vista solo recibe la petición, revisa permisos y responde. Las reglas
de negocio están en asignacion.py y reglas.py, para poder probarlas y
reutilizarlas sin pasar por HTTP.
"""

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from conferencias.models import Conferencia
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .asignacion import asignar_jurados_automaticamente


class AsignacionAutomaticaView(APIView):
    """
    POST /api/revisiones/asignar-automatico/   (HU-25)

    Asigna automáticamente 3 jurados del Comité a cada artículo POSTULADO
    de la edición vigente, una vez cerrada la postulación. No recibe datos.

    Quién puede usarlo: un miembro del Comité Científico (rol activo COMITE).

    Respuestas:
      - 200 OK: resumen de la asignación:
          {"conferencia": {...},
           "resumen": {"articulos_asignados": 4, "articulos_sin_asignar": 0, "articulos_sin_pdf": 1},
           "asignaciones": [{"articulo": {...}, "linea_tematica": "...",
                             "jurados": [{"id", "nombre", "especialista", "nuevo"}, ...]}],
           "sin_asignar": [{"articulo": {...}, "motivo": "..."}],
           "sin_pdf": [{"id", "titulo"}],
           "alertas": ["Artículo #7 ...: solo 1 de 3 jurados son especialistas en ..."],
           "carga_por_jurado": [{"id", "nombre", "revisiones_pendientes"}]}
        Se puede repetir: si no hay artículos pendientes, responde 200 con
        las listas vacías y no duplica nada.
      - 400 Bad Request: no hay edición vigente, la postulación sigue abierta
                         o el plazo de revisión ya venció.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden: el rol activo no es COMITE.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    def post(self, request):
        conferencia = Conferencia.objects.vigente()
        resultado = asignar_jurados_automaticamente(conferencia, request.user)
        return Response(resultado, status=status.HTTP_200_OK)