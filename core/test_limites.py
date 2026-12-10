"""
Pruebas del límite de intentos en los formularios públicos (core/limites.py).

En las pruebas automáticas los límites están desactivados (settings.py).
Aquí cada prueba fija un límite pequeño con override_settings y limpia la
caché, que es donde DRF lleva la cuenta de las peticiones por IP.

Cubren:
  - Los cuatro endpoints: al superar el límite responden 429 con un mensaje
    en español y el encabezado Retry-After.
  - El límite es por IP y por endpoint: otra IP u otro formulario no se bloquean.
  - Detrás de un proxy (NUM_PROXIES=1) se usa la IP real, y no se puede
    esquivar el límite inventando el encabezado X-Forwarded-For.
"""

from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

# Límites pequeños para no hacer cientos de peticiones en cada prueba.
LIMITES = {"login": "3/min", "registro": "2/hour", "solicitar_pin": "2/hour", "confirmar_pin": "2/hour"}


@override_settings(LIMITES_DE_INTENTOS=LIMITES)
@patch("autenticacion.serializers.verificar_captcha", return_value=True)
class LimiteDeIntentosTests(APITestCase):
    def setUp(self):
        cache.clear()

    # ------------------------------------------------------------- Ayudas
    def login(self, **extra):
        return self.client.post(
            reverse("autenticacion:login"),
            {"correo": "nadie@correo.com", "clave": "ClaveMala123", "captcha": "token"},
            format="json", **extra,
        )

    def agotar(self, peticion, cantidad):
        """Hace "cantidad" peticiones permitidas y devuelve la siguiente."""
        for _ in range(cantidad):
            self.assertNotEqual(peticion().status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        return peticion()

    def assert_bloqueada(self, respuesta):
        self.assertEqual(respuesta.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertTrue(str(respuesta.data["detail"]).startswith("Demasiados intentos. Intente de nuevo en"))
        self.assertGreater(int(respuesta["Retry-After"]), 0)

    # ----------------------------------------------- Los cuatro formularios
    def test_login_se_bloquea_al_superar_el_limite(self, captcha_falso):
        self.assert_bloqueada(self.agotar(self.login, 3))

    def test_el_bloqueo_no_revisa_la_clave_ni_consulta_a_google(self, captcha_falso):
        self.agotar(self.login, 3)
        captcha_falso.reset_mock()

        self.assert_bloqueada(self.login())
        captcha_falso.assert_not_called()

    def test_registro_solicitar_y_confirmar_pin_tienen_su_limite(self, captcha_falso):
        formularios = {
            "registro": (reverse("usuarios:registro-autor"), {"captcha": "token"}),
            "solicitar_pin": (reverse("autenticacion:solicitar-pin"), {"correo": "nadie@correo.com", "captcha": "token"}),
            "confirmar_pin": (reverse("autenticacion:confirmar-pin"), {"correo": "nadie@correo.com", "pin": "123456",
                                                                       "clave": "NuevaClave123", "confirmacion_clave": "NuevaClave123"}),
        }
        for nombre, (url, datos) in formularios.items():
            with self.subTest(formulario=nombre):
                peticion = lambda: self.client.post(url, datos, format="json")  # noqa: E731
                self.assert_bloqueada(self.agotar(peticion, 2))

    # ---------------------------------------- Por IP y por formulario
    def test_otra_ip_no_queda_bloqueada(self, captcha_falso):
        self.agotar(self.login, 3)

        respuesta = self.login(REMOTE_ADDR="10.0.0.99")

        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_agotar_el_login_no_bloquea_el_registro(self, captcha_falso):
        self.agotar(self.login, 3)

        respuesta = self.client.post(reverse("usuarios:registro-autor"), {"captcha": "token"}, format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    # ------------------------------------------------ Detrás de un proxy
    @override_settings(REST_FRAMEWORK={
        "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
        "NUM_PROXIES": 1,
    })
    def test_detras_del_proxy_cuenta_la_ip_real_y_no_se_puede_falsificar(self, captcha_falso):
        # El proxy de Render agrega la IP real AL FINAL de X-Forwarded-For.
        def desde(ip_real, inventada="1.1.1.1"):
            return lambda: self.login(HTTP_X_FORWARDED_FOR=f"{inventada}, {ip_real}")

        # El atacante cambia la IP inventada en cada intento: igual se bloquea.
        intentos = iter(f"9.9.9.{n}" for n in range(10))
        self.assert_bloqueada(self.agotar(lambda: desde("200.1.1.1", next(intentos))(), 3))

        # Otra persona real, detrás del mismo proxy, no queda bloqueada.
        self.assertEqual(desde("200.2.2.2")().status_code, status.HTTP_401_UNAUTHORIZED)