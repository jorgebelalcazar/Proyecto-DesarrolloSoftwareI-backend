"""
Vistas (endpoints) de la agenda del evento.

  GET y POST /api/salas/           -> salas de una edición (HU-35, Admin o Comité).
  GET, PUT y PATCH /api/salas/{id}/ -> una sala (HU-35, Admin o Comité).

No hay DELETE: en la agenda (HU-36 y HU-37) las presentaciones quedan
asignadas a una sala; borrarla las dejaría sin lugar.
"""

from rest_framework import generics
from rest_framework.exceptions import ValidationError

from conferencias.models import Conferencia
from usuarios.permisos import IsAdminOrComitePermission

from .models import Sala
from .serializers import SalaSerializer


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