"""
Vistas (endpoints) de la agenda del evento.

  GET y POST /api/salas/                     -> salas de una edición (HU-35, Admin o Comité).
  GET, PUT y PATCH /api/salas/{id}/          -> una sala (HU-35, Admin o Comité).
  POST /api/agenda/generar-ia/               -> propuesta de agenda en borrador (HU-36, Admin o Comité).
  GET, PUT y PATCH /api/agenda/sesiones/{id}/       -> editar una sesión (HU-37, Comité).
  GET /api/agenda/presentaciones/{id}/       -> ficha pública de una ponencia (HU-40, cualquier usuario).
  PUT y PATCH /api/agenda/presentaciones/{id}/ -> editar una ponencia (HU-37, Comité).
  GET y PATCH /api/agenda/publicar/          -> revisar y publicar la agenda (HU-38, Comité).
  GET /api/agenda/                           -> agenda general con filtros (HU-39, cualquier usuario).

No hay DELETE: en la agenda (HU-36 y HU-37) las presentaciones quedan
asignadas a una sala; borrarla las dejaría sin lugar.
"""

from django.db.models import Prefetch
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from conferencias.jornada import dias_de_la_agenda
from conferencias.models import Conferencia
from core.models import LineaTematica
from core.openapi import OBJETO
from usuarios.models import Rol
from usuarios.permisos import (
    IsAdminOrComitePermission,
    RequiereRolActivo,
    ValidarRolActivo,
    obtener_rol_activo,
)

from .excepciones import AgendaNoGenerable, AgendaNoPublicable, SinEdicionVigente
from .filters import AgendaFilter
from .models import Presentacion, Sala, Sesion
from .serializers import (
    DIAS_SEMANA,
    AgendaSesionSerializer,
    PresentacionEditarSerializer,
    PresentacionFichaSerializer,
    PublicarAgendaSerializer,
    SalaSerializer,
    SesionEditarSerializer,
    SesionPropuestaSerializer,
)
from .services.agenda_builder_service import ConflictoAgendaError, persistir_borrador_agenda
from .services.ia_agenda_service import generar_propuesta_agenda
from .services.publicacion_agenda_service import publicar_agenda, resumen_publicacion


def validar_agenda_visible(request, conferencia):
    """
    La agenda se ve si ya está publicada (HU-38); en borrador, solo el Comité
    o el Administrador (rol activo) la ven, para revisarla. A los demás se
    les responde 404, como si no existiera todavía (CP-35).

    La usan la agenda general (HU-39) y la ficha de cada ponencia (HU-40).
    """
    if conferencia.agenda_publicada:
        return
    if obtener_rol_activo(request) not in (Rol.Nombre.COMITE, Rol.Nombre.ADMIN):
        raise NotFound("La agenda de la conferencia aún no ha sido publicada.")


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

    @extend_schema(request=None, responses={201: OBJETO})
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
    GET, PUT y PATCH /api/agenda/presentaciones/{id}/

    GET (HU-40.1a): ficha pública de la ponencia (ver PresentacionFichaSerializer),
      para el modal que se abre desde la agenda. La ve cualquier usuario con
      sesión iniciada si la agenda está publicada; en borrador, solo el Comité
      o el Administrador (validar_agenda_visible).
    PUT y PATCH (HU-37.1a y HU-37.1b): exclusivo del Comité Científico (rol
      activo COMITE). Reasigna la sala, el día o el horario de una ponencia y
      rechaza con 400 cualquier choque de sala, ponente/coautor o franja inválida.

    Respuestas:
      - 200 OK:           GET, la ficha; PUT o PATCH, la ponencia modificada.
      - 400 Bad Request:  PUT o PATCH con un choque o un dato inválido.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    PUT o PATCH sin rol activo COMITE; o X-Rol-Activo ajeno.
      - 404 Not Found:    no existe, o la agenda aún no se publica (GET de un no-comité).
      - 405 Method Not Allowed: DELETE.
    """

    http_method_names = ["get", "put", "patch", "head", "options"]
    roles_permitidos = [Rol.Nombre.COMITE]

    def es_consulta(self):
        return self.request.method in ("GET", "HEAD", "OPTIONS")

    def get_permissions(self):
        """Consultar: cualquier usuario autenticado. Editar: solo el Comité."""
        if self.es_consulta():
            return [IsAuthenticated(), ValidarRolActivo()]
        return [RequiereRolActivo()]

    def get_serializer_class(self):
        return PresentacionFichaSerializer if self.es_consulta() else PresentacionEditarSerializer

    def get_queryset(self):
        """
        La ficha sale en 2 consultas: la ponencia con sesión, conferencia, sala,
        artículo, línea y autor (select_related) y la de sus coautores.
        """
        if self.es_consulta():
            return Presentacion.objects.select_related(
                "sesion__conferencia", "sala", "articulo__linea_tematica", "articulo__autor_responsable",
            )
        return Presentacion.objects.select_related("sesion", "sala", "articulo")

    def get_object(self):
        presentacion = super().get_object()
        if self.es_consulta():
            validar_agenda_visible(self.request, presentacion.sesion.conferencia)
        return presentacion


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

    @extend_schema(responses=OBJETO)
    def get(self, request):
        return Response(resumen_publicacion(self.conferencia_vigente()))

    @extend_schema(request=PublicarAgendaSerializer, responses=OBJETO)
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


class AgendaGeneralView(APIView):
    """
    GET /api/agenda/   (HU-39.1a)

    Agenda general de la edición vigente, de lunes a viernes, con filtros
    combinables (ver AgendaFilter):

        /api/agenda/?dia=2027-05-17&sala=3&linea_tematica=1

    Quién la ve:
      - Agenda publicada (HU-38): cualquier usuario con sesión iniciada.
      - Agenda en borrador: solo el Comité o el Administrador (rol activo),
        para revisarla antes de publicar. Los demás reciben 404 (CP-35).

    Respuesta 200:
      {"conferencia": {"id": 3, "nombre": "Nexo 2027"},
       "agenda_publicada": true,
       "dias": [{"fecha": "2027-05-17", "dia_semana": "Lunes"}, ...],
       "salas": [{"id": 1, "nombre": "Sala 1"}, ...],
       "lineas_tematicas": [{"id": 1, "nombre": "..."}, ...],
       "total_presentaciones": 12,
       "sesiones": [{"id", "titulo", "fecha", "dia_semana", "sala",
                     "linea_tematica", "hora_inicio", "hora_fin", "estado",
                     "presentaciones": [{"id", "articulo_id", "titulo",
                                         "autores", "hora_inicio", "hora_fin", "orden"}]}]}
    "dias", "salas" y "lineas_tematicas" no dependen de los filtros: son las
    pestañas y las opciones de los selectores.

    Rendimiento (criterio 2, <= 1.5 s): un número fijo de consultas, sin
    importar cuántas sesiones haya (select_related y prefetch_related).

    Respuestas:
      - 200 OK:           la agenda.
      - 400 Bad Request:  un filtro con un valor que no existe.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    X-Rol-Activo con un rol que el usuario no tiene.
      - 404 Not Found:    no hay edición vigente, o la agenda aún no se publica.

    Usa los permisos por defecto del proyecto (settings.py): usuario
    autenticado y validación del encabezado X-Rol-Activo (HU-04).
    """

    @extend_schema(responses=OBJETO)
    def get(self, request):
        conferencia = Conferencia.objects.vigente()
        if conferencia is None:
            raise NotFound("No hay una edición de la conferencia vigente.")

        validar_agenda_visible(request, conferencia)

        sesiones = (
            Sesion.objects.filter(conferencia=conferencia)
            .select_related("sala", "linea_tematica")
            .prefetch_related(Prefetch(
                "presentaciones",
                queryset=Presentacion.objects.select_related("articulo__autor_responsable")
                .prefetch_related("articulo__coautores")
                .order_by("orden", "hora_inicio"),
            ))
            .order_by("fecha", "hora_inicio", "sala__nombre")
        )
        filtro = AgendaFilter(request.query_params, queryset=sesiones)
        if not filtro.is_valid():
            raise ValidationError(filtro.errors)

        datos_sesiones = AgendaSesionSerializer(filtro.qs, many=True).data
        return Response({
            "conferencia": {"id": conferencia.id, "nombre": conferencia.nombre},
            "agenda_publicada": conferencia.agenda_publicada,
            "dias": [
                {"fecha": dia, "dia_semana": DIAS_SEMANA[dia.weekday()]}
                for dia in dias_de_la_agenda(conferencia)
            ],
            "salas": list(conferencia.salas.order_by("nombre").values("id", "nombre")),
            "lineas_tematicas": list(LineaTematica.objects.order_by("id").values("id", "nombre")),
            "total_presentaciones": sum(len(sesion["presentaciones"]) for sesion in datos_sesiones),
            "sesiones": datos_sesiones,
        })