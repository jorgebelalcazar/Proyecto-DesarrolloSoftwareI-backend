"""
Vistas (endpoints) de la agenda del evento.

  GET y POST /api/salas/           -> salas de una edición (HU-35, Admin o Comité).
  GET, PUT y PATCH /api/salas/{id}/ -> una sala (HU-35, Admin o Comité).

No hay DELETE: en la agenda (HU-36 y HU-37) las presentaciones quedan
asignadas a una sala; borrarla las dejaría sin lugar.
"""

from rest_framework import status
from rest_framework import generics
from rest_framework.exceptions import ValidationError

from conferencias.models import Conferencia
from usuarios.permisos import IsAdminOrComitePermission
from rest_framework.permissions import IsAuthenticated, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import Sala
from .serializers import SalaSerializer
from .services.ia_agenda_service import generar_propuesta_agenda
from .services.agenda_builder_service import ConflictoAgendaError, persistir_borrador_agenda
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .models import Presentacion, Sesion
from .serializers import PresentacionEditarSerializer, SesionEditarSerializer

class SalasView(generics.ListCreateAPIView):
    """
    GET y POST /api/salas/   (HU-35.1a)

    GET: salas de la edición vigente, ordenadas por nombre. Con
      ?conferencia=3 devuelve las de otra edición (por ejemplo, una pasada).
      Si no hay edición vigente, la lista es vacía.
    POST: crea una sala en la edición vigente (ver SalaSerializer).

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo ADMIN o COMITE (HU-35, criterio 1).

    Respuestas:
      - 200 OK:           GET; la lista de salas.
      - 201 Created:      POST; la sala creada.
      - 400 Bad Request:  un campo inválido, un nombre repetido en la edición,
                          no hay edición vigente, o ?conferencia= no es un número.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es ADMIN ni COMITE.
    """

    serializer_class = SalaSerializer
    permission_classes = [IsAdminOrComitePermission]

    def get_queryset(self):
        """Salas de la edición pedida en ?conferencia=, o de la vigente."""
        conferencia_id = self.request.query_params.get("conferencia")
        if conferencia_id is not None:
            try:
                conferencia_id = int(conferencia_id)
            except ValueError:
                raise ValidationError({"conferencia": ["Debe ser el id numérico de una edición."]})
            return Sala.objects.filter(conferencia_id=conferencia_id)

        vigente = Conferencia.objects.vigente()
        if vigente is None:
            return Sala.objects.none()
        return Sala.objects.filter(conferencia=vigente)


class SalaDetalleView(generics.RetrieveUpdateAPIView):
    """
    GET, PUT y PATCH /api/salas/{id}/   (HU-35.1a)

    Con PATCH se envían solo los campos que cambian; con PUT, todos. La sala
    sigue en su edición: "conferencia" no se puede cambiar.

    Respuestas:
      - 200 OK:           los datos de la sala (también después de modificarla).
      - 400 Bad Request:  un campo inválido o un nombre repetido en la edición.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es ADMIN ni COMITE.
      - 404 Not Found:    no existe una sala con ese id.
      - 405 Method Not Allowed: DELETE.
    """

    serializer_class = SalaSerializer
    permission_classes = [IsAdminOrComitePermission]
    queryset = Sala.objects.all()
    http_method_names = ["get", "put", "patch", "head", "options"]
    
    
class IsComiteOAdmin(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        rol_activo = request.headers.get("X-Rol-Activo", "").upper()
        if rol_activo in {"COMITE", "ADMIN"}:
            if hasattr(user, "roles"):
                return user.roles.filter(nombre__in=["COMITE", "ADMIN"]).exists()
            return getattr(user, "rol", "").upper() in {"COMITE", "ADMIN"}
        return getattr(user, "is_staff", False)


class GenerarAgendaIAView(APIView):
    permission_classes = [IsAuthenticated, IsComiteOAdmin]

    def post(self, request):
        conferencia = Conferencia.objects.vigente()
        if conferencia is None:
            return Response(
                {"detail": "No existe una edición vigente de la conferencia."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            resultado_ia = generar_propuesta_agenda(conferencia)
            guardado = persistir_borrador_agenda(conferencia, resultado_ia["propuesta"])
        except (ValueError, ConflictoAgendaError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                "conferencia_id": conferencia.id,
                "motor_utilizado": resultado_ia["motor_utilizado"],
                "total_articulos_avalados": resultado_ia["total_articulos_avalados"],
                "total_programados": resultado_ia["total_programados"],
                "sesiones_creadas": guardado["sesiones_creadas"],
                "presentaciones_creadas": guardado["presentaciones_creadas"],
                "sesiones": guardado["sesiones"],
                "propuesta": resultado_ia["propuesta"],
            },
            status=status.HTTP_201_CREATED,
        )



class SesionEditarView(generics.RetrieveUpdateAPIView):
    """
    GET, PUT y PATCH /api/agenda/sesiones/{id}/   (HU-37.1a y HU-37.1b)

    Exclusivo para el Comité Científico (rol activo COMITE). Permite consultar
    o reasignar la sala, el día, el horario, la línea temática o el título de
    una sesión y desplazar sus presentaciones sin choques.
    """

    serializer_class = SesionEditarSerializer
    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]
    queryset = Sesion.objects.select_related(
        "conferencia", "sala", "linea_tematica"
    ).prefetch_related("presentaciones__articulo")
    http_method_names = ["get", "put", "patch", "head", "options"]


class PresentacionEditarView(generics.RetrieveUpdateAPIView):
    """
    GET, PUT y PATCH /api/agenda/presentaciones/{id}/   (HU-37.1a y HU-37.1b)

    Exclusivo para el Comité Científico (rol activo COMITE). Permite consultar
    o reasignar la sala, el día, el horario, la sesión o el orden de una ponencia.
    Rechaza con HTTP 400 cualquier choque de sala, ponente/coautor o franja inválida.
    """

    serializer_class = PresentacionEditarSerializer
    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]
    queryset = Presentacion.objects.select_related("sesion", "sala", "articulo")
    http_method_names = ["get", "put", "patch", "head", "options"]