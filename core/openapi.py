"""
Ajustes del esquema OpenAPI (HU-44).

drf-spectacular arma el esquema a partir de las vistas. Este módulo agrega lo
que no puede deducir solo.
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import inline_serializer
from rest_framework import serializers


def agregar_rol_activo(result, generator, request, public):
    """
    Agrega el encabezado X-Rol-Activo como credencial opcional.

    En cada endpoint protegido con JWT se ofrecen dos opciones de seguridad:
      - token + rol activo (usuarios con varios roles, HU-04);
      - solo el token (usuarios con un único rol).
    Así Swagger UI envía el encabezado X-Rol-Activo si se llenó en Authorize.
    """
    for metodos in result.get("paths", {}).values():
        for operacion in metodos.values():
            seguridad = operacion.get("security") if isinstance(operacion, dict) else None
            if not seguridad:
                continue
            if any("jwtAuth" in opcion for opcion in seguridad):
                operacion["security"] = [{"jwtAuth": [], "rolActivo": []}] + seguridad
    return result


# ---------------------------------------------------------------------------
# Respuestas comunes para @extend_schema en las vistas basadas en APIView.
# ---------------------------------------------------------------------------
# Las APIView arman su respuesta a mano, así que drf-spectacular no puede
# deducir su forma. Estas piezas se reutilizan en varias vistas.

# Respuesta con solo un mensaje: {"detail": "..."}.
MENSAJE = inline_serializer("Mensaje", {"detail": serializers.CharField()})

# Objeto JSON cuya forma se describe en la documentación de la vista.
OBJETO = OpenApiTypes.OBJECT
