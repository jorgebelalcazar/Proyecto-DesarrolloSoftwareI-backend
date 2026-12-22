"""
Pruebas de la documentación de la API (HU-44): esquema OpenAPI y Swagger UI.

Cubren:
  - /api/esquema/ y /api/docs/ son públicos (no piden token).
  - El esquema trae el login con su respuesta, el JWT y el rol activo.
  - El esquema se genera sin errores ni advertencias: si alguien agrega un
    endpoint que drf-spectacular no puede documentar, esta prueba falla.
  - Con la API solo-JSON de producción, Swagger UI sigue funcionando.
"""

import os
import tempfile

import yaml
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from core.openapi import agregar_rol_activo


class DocumentacionPublicaTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def esquema(self):
        respuesta = self.client.get("/api/esquema/")
        self.assertEqual(respuesta.status_code, 200)
        return yaml.safe_load(respuesta.content)

    def test_el_esquema_es_publico_y_describe_la_api(self):
        esquema = self.esquema()

        self.assertEqual(esquema["info"]["title"], "Nexo API")
        self.assertIn("/api/auth/login/", esquema["paths"])
        self.assertIn("/api/dashboard/admin/", esquema["paths"])
        self.assertEqual(
            set(esquema["components"]["securitySchemes"]) & {"jwtAuth", "rolActivo"},
            {"jwtAuth", "rolActivo"},
        )

    def test_el_esquema_en_json(self):
        respuesta = self.client.get("/api/esquema/?format=json")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["info"]["title"], "Nexo API")

    def test_login_documenta_los_tokens_y_endpoints_protegidos_el_rol(self):
        esquema = self.esquema()
        login = esquema["components"]["schemas"]["RespuestaLogin"]["properties"]
        dashboard = esquema["paths"]["/api/dashboard/admin/"]["get"]

        self.assertEqual(set(login), {"access", "refresh", "usuario"})
        self.assertIn({"jwtAuth": [], "rolActivo": []}, dashboard["security"])
        self.assertIn("conferencia", [p["name"] for p in dashboard["parameters"]])

    def test_swagger_ui_es_publico(self):
        respuesta = self.client.get("/api/docs/")

        self.assertEqual(respuesta.status_code, 200)
        self.assertIn(b"swagger-ui", respuesta.content)

    @override_settings(
        REST_FRAMEWORK={
            "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
            "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
        }
    )
    def test_en_produccion_la_documentacion_sigue_funcionando(self):
        # En producción la API responde solo JSON (settings.py, PRODUCCION).
        self.assertEqual(self.client.get("/api/docs/").status_code, 200)
        self.assertEqual(self.client.get("/api/esquema/").status_code, 200)


class EsquemaSinAdvertenciasTests(SimpleTestCase):
    def test_el_esquema_se_genera_sin_errores_ni_advertencias(self):
        with tempfile.TemporaryDirectory() as carpeta:
            archivo = os.path.join(carpeta, "esquema.yml")
            # --fail-on-warn: cualquier advertencia de drf-spectacular falla la prueba.
            call_command("spectacular", "--validate", "--fail-on-warn", "--file", archivo)

            with open(archivo, encoding="utf-8") as contenido:
                self.assertIn("Nexo API", contenido.read())


class AgregarRolActivoTests(SimpleTestCase):
    def test_agrega_la_opcion_token_mas_rol_solo_donde_hay_jwt(self):
        esquema = {
            "paths": {
                "/privado/": {"get": {"security": [{"jwtAuth": []}]}},
                "/publico/": {"post": {"security": [{}]}},
                "/sin-seguridad/": {"get": {}},
            }
        }

        resultado = agregar_rol_activo(esquema, None, None, True)

        self.assertEqual(
            resultado["paths"]["/privado/"]["get"]["security"],
            [{"jwtAuth": [], "rolActivo": []}, {"jwtAuth": []}],
        )
        self.assertEqual(resultado["paths"]["/publico/"]["post"]["security"], [{}])
        self.assertNotIn("security", resultado["paths"]["/sin-seguridad/"]["get"])
