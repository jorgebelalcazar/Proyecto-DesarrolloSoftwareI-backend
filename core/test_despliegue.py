"""
Pruebas de la configuración de producción (HU-44).

Cubren:
  - settings.py lee del entorno los dominios (ALLOWED_HOSTS, CORS y CSRF) y
    agrega solo el dominio que Render escribe en RENDER_EXTERNAL_HOSTNAME.
  - PRODUCCION=True activa HTTPS (redirección, cookies seguras y HSTS),
    WhiteNoise y respuestas solo en JSON, sin alertas en "check --deploy";
    en local y en las pruebas queda apagado.
  - /api/salud/ no se redirige a HTTPS, para el chequeo interno de Render.
  - Brevo por API: el PIN de recuperación sale por HTTPS con la clave en el
    encabezado "api-key", y si Brevo lo rechaza, responde 503 sin guardar el PIN.

Las pruebas de settings.py lo cargan en un proceso aparte, con las variables
de entorno de cada caso, porque Django lee settings.py una sola vez.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from anymail.exceptions import AnymailAPIError, AnymailRecipientsRefused
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from usuarios.models import CodigoRecuperacion, Usuario

RAIZ_DEL_PROYECTO = Path(__file__).resolve().parent.parent

# Variables que comparten todos los casos; cada prueba agrega las suyas.
# PYTHON_DOTENV_DISABLED: el proceso aparte NO lee el .env de quien corre las
# pruebas (con DEBUG=True o sus propios dominios, cambiaría los resultados).
ENTORNO_BASE = {
    "PYTHON_DOTENV_DISABLED": "1",
    "DJANGO_SETTINGS_MODULE": "config.settings",
    "DATABASE_URL": "sqlite:///no-se-usa.sqlite3",
    "SECRET_KEY": "clave-de-prueba-larga-y-aleatoria-solo-para-estas-pruebas-1234567890",
}

# Variables del entorno real que podrían cambiar el resultado de las pruebas.
VARIABLES_A_LIMPIAR = (
    "ALLOWED_HOSTS", "CORS_ALLOWED_ORIGINS", "CSRF_TRUSTED_ORIGINS",
    "PRODUCCION", "DEBUG", "RENDER_EXTERNAL_HOSTNAME",
)


def ejecutar_django(codigo, **variables):
    """Ejecuta "codigo" con Django cargado y las variables indicadas; devuelve su salida."""
    entorno = {clave: valor for clave, valor in os.environ.items() if clave not in VARIABLES_A_LIMPIAR}
    entorno.update(ENTORNO_BASE, **variables)
    programa = "import django, json\ndjango.setup()\nfrom django.conf import settings\n" + codigo
    resultado = subprocess.run(
        [sys.executable, "-c", programa],
        cwd=RAIZ_DEL_PROYECTO, env=entorno, capture_output=True, text=True, timeout=60,
    )
    if resultado.returncode != 0:
        raise AssertionError(resultado.stderr)
    return resultado.stdout


def leer_settings(*nombres, **variables):
    """Valores de settings.py con las variables de entorno indicadas."""
    codigo = f"print(json.dumps({{n: getattr(settings, n, None) for n in {list(nombres)!r}}}))"
    return json.loads(ejecutar_django(codigo, **variables))


class SettingsDeProduccionTests(SimpleTestCase):
    def test_en_local_usa_localhost_y_vite_sin_https(self):
        valores = leer_settings(
            "ALLOWED_HOSTS", "CORS_ALLOWED_ORIGINS", "CSRF_TRUSTED_ORIGINS", "SECURE_SSL_REDIRECT",
            "MIDDLEWARE",
        )

        self.assertEqual(valores["ALLOWED_HOSTS"], ["127.0.0.1", "localhost"])
        self.assertEqual(valores["CORS_ALLOWED_ORIGINS"], ["http://localhost:5173"])
        self.assertEqual(valores["CSRF_TRUSTED_ORIGINS"], [])
        self.assertFalse(valores["SECURE_SSL_REDIRECT"])
        self.assertNotIn("whitenoise.middleware.WhiteNoiseMiddleware", valores["MIDDLEWARE"])

    def test_en_render_toma_los_dominios_del_entorno(self):
        valores = leer_settings(
            "ALLOWED_HOSTS", "CORS_ALLOWED_ORIGINS", "CSRF_TRUSTED_ORIGINS",
            ALLOWED_HOSTS="",
            RENDER_EXTERNAL_HOSTNAME="nexo-api.onrender.com",
            CORS_ALLOWED_ORIGINS=" https://nexo.vercel.app , https://nexo-git-main.vercel.app ",
        )

        self.assertEqual(valores["ALLOWED_HOSTS"], ["nexo-api.onrender.com"])
        self.assertEqual(
            valores["CORS_ALLOWED_ORIGINS"],
            ["https://nexo.vercel.app", "https://nexo-git-main.vercel.app"],
        )
        self.assertEqual(valores["CSRF_TRUSTED_ORIGINS"], ["https://nexo-api.onrender.com"])

    def test_brevo_toma_la_clave_y_el_motor_del_entorno(self):
        valores = leer_settings(
            "ANYMAIL", "EMAIL_BACKEND",
            BREVO_API_KEY="clave-de-brevo",
            EMAIL_BACKEND="anymail.backends.brevo.EmailBackend",
        )

        self.assertEqual(valores["ANYMAIL"], {"BREVO_API_KEY": "clave-de-brevo"})
        self.assertEqual(valores["EMAIL_BACKEND"], "anymail.backends.brevo.EmailBackend")

    def test_produccion_activa_https_y_cookies_seguras(self):
        valores = leer_settings(
            "SECURE_SSL_REDIRECT", "SECURE_PROXY_SSL_HEADER", "SESSION_COOKIE_SECURE",
            "CSRF_COOKIE_SECURE", "SECURE_HSTS_SECONDS", "SECURE_REDIRECT_EXEMPT", "MIDDLEWARE",
            PRODUCCION="True",
        )

        self.assertTrue(valores["SECURE_SSL_REDIRECT"])
        self.assertEqual(valores["SECURE_PROXY_SSL_HEADER"], ["HTTP_X_FORWARDED_PROTO", "https"])
        self.assertTrue(valores["SESSION_COOKIE_SECURE"] and valores["CSRF_COOKIE_SECURE"])
        self.assertGreater(valores["SECURE_HSTS_SECONDS"], 0)
        self.assertEqual(valores["SECURE_REDIRECT_EXEMPT"], [r"^api/salud/$"])
        # WhiteNoise, justo después de SecurityMiddleware.
        seguridad = valores["MIDDLEWARE"].index("django.middleware.security.SecurityMiddleware")
        self.assertEqual(
            valores["MIDDLEWARE"][seguridad + 1], "whitenoise.middleware.WhiteNoiseMiddleware"
        )

    def test_en_produccion_la_api_responde_solo_json(self):
        local = leer_settings("REST_FRAMEWORK")["REST_FRAMEWORK"]
        produccion = leer_settings("REST_FRAMEWORK", PRODUCCION="True")["REST_FRAMEWORK"]

        self.assertEqual(
            produccion["DEFAULT_RENDERER_CLASSES"], ["rest_framework.renderers.JSONRenderer"]
        )
        # En local se conserva la vista navegable de DRF para probar a mano.
        self.assertNotIn("DEFAULT_RENDERER_CLASSES", local)

    def test_check_deploy_no_tiene_alertas_en_produccion(self):
        salida = subprocess.run(
            [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
            cwd=RAIZ_DEL_PROYECTO,
            env={
                **{k: v for k, v in os.environ.items() if k not in VARIABLES_A_LIMPIAR},
                **ENTORNO_BASE,
                "PRODUCCION": "True",
                "RENDER_EXTERNAL_HOSTNAME": "nexo-api.onrender.com",
            },
            capture_output=True, text=True, timeout=60,
        )

        self.assertEqual(salida.returncode, 0, salida.stdout + salida.stderr)
@override_settings(
    SECURE_SSL_REDIRECT=True,
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    SECURE_REDIRECT_EXEMPT=[r"^api/salud/$"],
)
class RedireccionHttpsTests(APITestCase):
    """
    Con las reglas de producción, todo va a HTTPS menos el chequeo de salud.

    /api/salud/ consulta la versión de PostgreSQL (SELECT version()), que no
    existe en SQLite. Aquí se simula esa respuesta: lo que se prueba es la
    redirección, no la base de datos.
    """

    def setUp(self):
        conexion = MagicMock()
        conexion.cursor.return_value.__enter__.return_value.fetchone.return_value = ["PostgreSQL 16"]
        parche = patch("core.views.connection", conexion)
        parche.start()
        self.addCleanup(parche.stop)

    def test_salud_responde_200_por_http_para_el_chequeo_de_render(self):
        self.assertEqual(self.client.get("/api/salud/").status_code, status.HTTP_200_OK)

    def test_el_resto_se_redirige_a_https(self):
        respuesta = self.client.get("/api/lineas-tematicas/")

        self.assertEqual(respuesta.status_code, status.HTTP_301_MOVED_PERMANENTLY)
        self.assertTrue(respuesta["Location"].startswith("https://"))

    def test_detras_del_proxy_de_render_no_se_redirige(self):
        respuesta = self.client.get("/api/salud/", HTTP_X_FORWARDED_PROTO="https")

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)


@override_settings(
    EMAIL_BACKEND="anymail.backends.brevo.EmailBackend",
    ANYMAIL={"BREVO_API_KEY": "clave-de-prueba"},
    DEFAULT_FROM_EMAIL="Nexo <nexo@ejemplo.com>",
)
@patch("autenticacion.serializers.verificar_captcha", return_value=True)
class CorreoPorBrevoTests(APITestCase):
    def setUp(self):
        self.usuario = Usuario.objects.create_user(
            "ana@correo.com", "ClaveSegura123",
            nombres="Ana", apellidos="Pérez",
            afiliacion="Universidad del Valle", pais="Colombia",
        )
        self.url = reverse("autenticacion:solicitar-pin")

    def solicitar(self):
        return self.client.post(
            self.url, {"correo": "ana@correo.com", "captcha": "token"}, format="json"
        )

    @patch("requests.Session.request")
    def test_el_pin_sale_por_la_api_de_brevo(self, peticion, captcha_falso):
        peticion.return_value = Mock(
            status_code=201, text='{"messageId": "<1@brevo>"}',
            json=Mock(return_value={"messageId": "<1@brevo>"}),
        )

        respuesta = self.solicitar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        llamada = peticion.call_args.kwargs
        self.assertEqual(llamada["method"].upper(), "POST")
        self.assertTrue(llamada["url"].startswith("https://api.brevo.com/"))
        self.assertEqual(llamada["headers"]["api-key"], "clave-de-prueba")
        enviado = json.loads(llamada["data"])
        self.assertEqual(enviado["to"], [{"email": "ana@correo.com"}])
        self.assertEqual(enviado["sender"]["email"], "nexo@ejemplo.com")
        self.assertEqual(CodigoRecuperacion.objects.filter(usuario=self.usuario).count(), 1)

    def test_si_brevo_rechaza_el_correo_responde_503_sin_guardar_el_pin(self, captcha_falso):
        for error in (AnymailRecipientsRefused("rechazado"), AnymailAPIError("clave inválida")):
            with self.subTest(error=type(error).__name__):
                with patch("autenticacion.recuperacion.send_mail", side_effect=error):
                    respuesta = self.solicitar()

                self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
                self.assertFalse(CodigoRecuperacion.objects.filter(usuario=self.usuario).exists())