"""
Límite de intentos (throttling) para los formularios públicos.

El CAPTCHA frena a los robots, pero no a una persona (o a un script que
resuelve captchas) que repite intentos muy rápido. Por eso los endpoints
públicos sensibles aceptan solo cierta cantidad de peticiones por IP:

  | Alcance (scope) | Endpoint                          | Límite por defecto |
  |-----------------|-----------------------------------|--------------------|
  | login           | POST /api/auth/login/             | 20 por minuto      |
  | registro        | POST /api/usuarios/registro-autor/| 10 por hora        |
  | solicitar_pin   | POST /api/auth/solicitar-pin/     | 5 por hora         |
  | confirmar_pin   | POST /api/auth/confirmar-pin/     | 10 por hora        |

Los límites se configuran en settings.LIMITES_DE_INTENTOS (y se pueden
cambiar desde el .env). Al superarlos, la API responde 429 Too Many Requests
con el encabezado Retry-After (segundos que faltan).

Está en "core" porque lo usan dos módulos: usuarios (registro) y
autenticacion (login y PIN).
"""

from django.conf import settings
from rest_framework.exceptions import Throttled
from rest_framework.throttling import ScopedRateThrottle


class DemasiadosIntentos(Throttled):
    """Se superó el límite de intentos. Responde 429 con un mensaje en español."""

    default_detail = "Demasiados intentos."
    extra_detail_singular = "Intente de nuevo en {wait} segundo."
    extra_detail_plural = "Intente de nuevo en {wait} segundos."


class LimiteDeIntentos(ScopedRateThrottle):
    """
    Cuenta las peticiones por IP y por alcance (scope) de la vista.

    Se diferencia de ScopedRateThrottle de DRF en que lee el límite de
    settings.LIMITES_DE_INTENTOS en CADA petición. Así:
      - un alcance sin límite configurado no se restringe (en las pruebas
        automáticas se desactivan todos, ver settings.py);
      - las pruebas pueden fijar un límite propio con override_settings.

    La IP sale de REMOTE_ADDR o, detrás del proxy de Render, del encabezado
    X-Forwarded-For según REST_FRAMEWORK["NUM_PROXIES"].
    """

    def get_rate(self):
        return settings.LIMITES_DE_INTENTOS.get(self.scope)


class LimitarIntentosMixin:
    """
    Agrega el límite de intentos a una vista.

    Uso:
        class LoginView(LimitarIntentosMixin, APIView):
            throttle_scope = "login"
    """

    throttle_classes = [LimiteDeIntentos]

    def throttled(self, request, wait):
        """Reemplaza el mensaje de DRF ("Solicitud fue regulada...") por uno claro."""
        raise DemasiadosIntentos(wait)