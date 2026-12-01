"""
Revocación de las sesiones de un usuario (HU-07 y HU-12).

Una "sesión" es un token de renovación (refresh) que Simple JWT registró
en la tabla de tokens emitidos (OutstandingToken) al iniciar sesión.
Revocarla es ponerla en la lista negra (BlacklistedToken): desde ese
momento /api/auth/refresh/ la rechaza con 401 y ya no entrega tokens de
acceso nuevos.

Los tokens de acceso no se guardan en ninguna tabla. Para cortarlos de
inmediato se usan dos reglas de settings.SIMPLE_JWT, que se revisan en
cada petición:
  - CHECK_REVOKE_TOKEN: el token deja de servir si la clave cambió (HU-07).
  - CHECK_USER_IS_ACTIVE (activa por defecto): deja de servir si la cuenta
    se desactivó (HU-12).
"""

from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken


def revocar_sesiones(usuario):
    """
    Pone en la lista negra todos los tokens de renovación vigentes del usuario.

    Cierra su sesión en TODOS los dispositivos: el computador del trabajo,
    el celular o el de alguien que le haya robado la sesión.

    Solo toma los tokens que aún no vencen y que no están en la lista negra:
    los vencidos ya no sirven y los revocados no se repiten.

    Devuelve cuántas sesiones se cerraron.
    """
    vigentes = list(
        OutstandingToken.objects.filter(
            user=usuario,
            expires_at__gt=timezone.now(),
            blacklistedtoken__isnull=True,
        )
    )
    # ignore_conflicts: si una sesión se cerró al mismo tiempo (por ejemplo,
    # un logout simultáneo), no falla por la restricción de unicidad.
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token=token) for token in vigentes], ignore_conflicts=True
    )
    return len(vigentes)