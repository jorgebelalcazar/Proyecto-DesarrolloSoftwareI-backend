"""
Vistas (endpoints) de la agenda del evento.

  GET y POST /api/salas/                     -> salas de una edición (HU-35, Admin o Comité).
  GET, PUT y PATCH /api/salas/{id}/          -> una sala (HU-35, Admin o Comité).
  POST /api/agenda/generar-ia/               -> propuesta de agenda en borrador (HU-36, Admin o Comité).
  GET, PUT y PATCH /api/agenda/sesiones/{id}/       -> editar una sesión (HU-37, Comité).
  GET, PUT y PATCH /api/agenda/presentaciones/{id}/ -> editar una ponencia (HU-37, Comité).
  GET y PATCH /api/agenda/publicar/          -> revisar y publicar la agenda (HU-38, Comité).

No hay DELETE: en la agenda (HU-36 y HU-37) las presentaciones quedan
asignadas a una sala; borrarla las dejaría sin lugar.
"""

from django.db.models import Prefetch
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from conferencias.models import Conferencia
from usuarios.models import Rol
from usuarios.permisos import IsAdminOrComitePermission, RequiereRolActivo

from .excepciones import AgendaNoGenerable, AgendaNoPublicable, SinEdicionVigente
from .models import Presentacion, Sala, Sesion
from .serializers import (
    PresentacionEditarSerializer,
    PublicarAgendaSerializer,
    SalaSerializer,
    SesionEditarSerializer,
    SesionPropuestaSerializer,
)
from .services.agenda_builder_service import ConflictoAgendaError, persistir_borrador_agenda
from .services.ia_agenda_service import generar_propuesta_agenda
from .services.publicacion_agenda_service import publicar_agenda, resumen_publicacion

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
    
    
class GenerarAgendaIAView(APIView):
    """
    POST /api/agenda/generar-ia/   (HU-36.1a, HU-36.1b y HU-36.1c)

    Genera la propuesta de agenda de la edición vigente y la guarda como
    BORRADOR en SESION y PRESENTACION. Cada llamada reemplaza el borrador
    anterior ("Generar nueva propuesta"). No recibe cuerpo.

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo ADMIN o COMITE.

    Respuestas:
      - 201 Created: el borrador guardado:
          {"conferencia_id": 3, "motor_utilizado": "IA_GEMINI",
           "total_articulos_avalados": 12, "total_programados": 12,
           "no_programados": [], "sesiones_creadas": 4,
           "presentaciones_creadas": 12, "sesiones": [...]}
        "motor_utilizado" es IA_GEMINI, FALLBACK_DETERMINISTICO (la IA no
        respondió bien) o NINGUNO (no hay artículos con aval).
        "no_programados" lista los artículos que no cupieron en la agenda.
      - 400 Bad Request: no hay edición vigente, la agenda ya está publicada,
        no hay salas o la jornada no deja franjas.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es ADMIN ni COMITE.
    """

    permission_classes = [IsAdminOrComitePermission]

    def post(self, request):
        conferencia = Conferencia.objects.vigente()
        if conferencia is None:
            raise SinEdicionVigente("No hay una edición de la conferencia vigente.")

        # La IA tarda varios segundos: se consulta FUERA de la transacción.
        propuesta = generar_propuesta_agenda(conferencia)
        try:
            sesiones = persistir_borrador_agenda(conferencia, propuesta["asignaciones"])
        except ConflictoAgendaError as error:
            raise AgendaNoGenerable(str(error))

        sesiones = (
            Sesion.objects.filter(pk__in=[sesion.pk for sesion in sesiones])
            .select_related("sala", "linea_tematica")
            .prefetch_related(Prefetch(
                "presentaciones",
                queryset=Presentacion.objects.select_related("articulo__autor_responsable").order_by("orden"),
            ))
            .order_by("fecha", "hora_inicio", "sala__nombre")
        )
        datos_sesiones = SesionPropuestaSerializer(sesiones, many=True).data
        titulos = dict(
            conferencia.articulos.filter(pk__in=propuesta["sin_programar"]).values_list("id", "titulo")
        )

        return Response(
            {
                "conferencia_id": conferencia.id,
                "motor_utilizado": propuesta["motor"],
                "total_articulos_avalados": propuesta["total_avalados"],
                "total_programados": len(propuesta["asignaciones"]),
                "no_programados": [
                    {"articulo_id": articulo_id, "titulo": titulos[articulo_id]}
                    for articulo_id in propuesta["sin_programar"]
                ],
                "sesiones_creadas": len(datos_sesiones),
                "presentaciones_creadas": len(propuesta["asignaciones"]),
                "sesiones": datos_sesiones,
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


class PublicarAgendaView(APIView):
    """
    GET y PATCH /api/agenda/publicar/   (HU-38.1a)

    GET: revisión antes de publicar (para el diálogo de confirmación):
      {"conferencia_id": 3, "agenda_publicada": false, "sesiones": 4,
       "presentaciones": 12, "articulos_con_aval": 13,
       "sin_horario": [{"articulo_id": 9, "titulo": "..."}],
       "sin_aval_en_agenda": [], "puede_publicar": true}

    PATCH: publica la agenda de la edición vigente. Cuerpo opcional:
      {"confirmar_sin_horario": true}   (si hay artículos con aval sin horario)

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo COMITE (exclusivo del Comité Científico).

    Respuestas:
      - 200 OK:          GET, el resumen; PATCH, el resumen ya publicado.
      - 400 Bad Request: no hay edición vigente, la agenda ya está publicada,
                         no hay sesiones, hay artículos sin aval en la agenda,
                         o hay artículos sin horario sin confirmar (trae "sin_horario").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    def conferencia_vigente(self):
        conferencia = Conferencia.objects.vigente()
        if conferencia is None:
            raise SinEdicionVigente("No hay una edición de la conferencia vigente.")
        return conferencia

    def get(self, request):
        return Response(resumen_publicacion(self.conferencia_vigente()))

    def patch(self, request):
        datos = PublicarAgendaSerializer(data=request.data)
        datos.is_valid(raise_exception=True)
        try:
            resumen = publicar_agenda(
                self.conferencia_vigente(),
                confirmar_sin_horario=datos.validated_data["confirmar_sin_horario"],
            )
        except AgendaNoPublicable as error:
            return Response(
                {"detail": error.mensaje, **error.datos}, status=status.HTTP_400_BAD_REQUEST
            )
        return Response({"detail": "La agenda quedó publicada.", **resumen})