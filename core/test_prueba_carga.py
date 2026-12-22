"""
Pruebas del script de carga (HU-44.1b): scripts/prueba_carga.py.

Cubren:
  - Disponibilidad: solo cuentan las respuestas sin error del servidor
    (código < 500); una falla de conexión o de tiempo cuenta en contra.
  - Criterios: disponibilidad >= 99 % y percentil 95 <= 1.5 s.
  - El calentamiento no entra en las estadísticas y el reporte no incluye el token.
  - Una ejecución real contra un servidor de pruebas de Django, con sesión.
"""

import os
import tempfile
from unittest.mock import MagicMock, patch

import requests
from django.test import LiveServerTestCase, SimpleTestCase
from rest_framework_simplejwt.tokens import RefreshToken

from scripts.prueba_carga import (
    Resultado,
    endpoints_a_medir,
    ejecutar,
    main,
    medir,
    percentil,
    resumir,
)
from usuarios.models import Rol, Usuario, UsuarioRol


def resultados(cantidad, segundos=0.2, codigo=200, endpoint="/api/salud/"):
    return [Resultado(endpoint, segundos, codigo) for _ in range(cantidad)]


class CalculosTests(SimpleTestCase):
    def test_disponible_es_cualquier_respuesta_que_no_sea_error_del_servidor(self):
        self.assertTrue(Resultado("/x", 0.1, 200).disponible)
        self.assertTrue(Resultado("/x", 0.1, 404).disponible)  # el servidor respondió bien
        self.assertFalse(Resultado("/x", 0.1, 500).disponible)
        self.assertFalse(Resultado("/x", 30.0, None, "ReadTimeout").disponible)

    def test_percentil(self):
        valores = [float(n) for n in range(1, 101)]
        self.assertAlmostEqual(percentil(valores, 50), 50.5)
        self.assertAlmostEqual(percentil(valores, 95), 95.05)
        self.assertEqual(percentil([], 95), 0.0)
        self.assertEqual(percentil([0.3], 95), 0.3)

    def test_99_por_ciento_cumple_y_98_no(self):
        con_una_falla = resultados(99) + [Resultado("/api/salud/", 30.0, None, "ReadTimeout")]
        con_dos_fallas = resultados(98) + resultados(2, codigo=503)

        self.assertTrue(resumir(con_una_falla)["cumple_disponibilidad"])
        self.assertFalse(resumir(con_dos_fallas)["cumple_disponibilidad"])
        self.assertEqual(resumir(con_dos_fallas)["global"]["disponibilidad"], 98.0)

    def test_el_tiempo_se_evalua_con_el_percentil_95(self):
        # 94 rápidas y 6 lentas: el p95 queda en las lentas.
        lentas = resultados(94) + resultados(6, segundos=2.0)
        # 96 rápidas y 4 lentas: el p95 sigue rápido.
        pocas_lentas = resultados(96) + resultados(4, segundos=2.0)

        self.assertFalse(resumir(lentas)["cumple_tiempo"])
        self.assertTrue(resumir(pocas_lentas)["aprobado"])

    def test_resumen_por_endpoint_con_codigos_y_fallas(self):
        datos = resultados(3) + resultados(1, codigo=404, endpoint="/api/agenda/") + [
            Resultado("/api/agenda/", 30.0, None, "ConnectionError")
        ]
        agenda = resumir(datos)["por_endpoint"]["/api/agenda/"]

        self.assertEqual((agenda["peticiones"], agenda["disponibles"], agenda["fallas"]), (2, 1, 1))
        self.assertEqual(agenda["codigos"], {"404": 1})

    def test_sin_peticiones_no_se_aprueba(self):
        self.assertFalse(resumir([])["aprobado"])

    def test_endpoints_segun_la_sesion_y_el_rol(self):
        self.assertEqual(endpoints_a_medir(None, "ADMIN"), ["/api/salud/"])
        con_sesion = endpoints_a_medir("token", "COMITE")
        self.assertIn("/api/conferencias/vigente/", con_sesion)
        self.assertEqual(con_sesion[-1], "/api/dashboard/comite/")

    def test_medir_no_lanza_excepciones_si_el_servidor_no_responde(self):
        sesion = MagicMock()
        sesion.get.side_effect = requests.Timeout("tardó demasiado")

        resultado = medir(sesion, "https://x", "/api/salud/", {})

        self.assertIsNone(resultado.codigo)
        self.assertEqual(resultado.error, "Timeout")


class EjecucionConSesionFalsaTests(SimpleTestCase):
    def sesion(self, codigo=200):
        sesion = MagicMock()
        sesion.get.return_value = MagicMock(status_code=codigo)
        return sesion

    def test_el_calentamiento_no_cuenta_y_se_reparten_las_peticiones(self):
        sesion = self.sesion()

        resumen, reporte = ejecutar("https://api.ejemplo.com/", 12, 3, token="secreto", sesion=sesion)

        # 12 medidas + 1 de calentamiento.
        self.assertEqual(sesion.get.call_count, 13)
        self.assertEqual(resumen["global"]["peticiones"], 12)
        self.assertEqual(len(resumen["por_endpoint"]), 5)  # salud + 3 lecturas + dashboard
        primera = sesion.get.call_args_list[0]
        self.assertEqual(primera.args[0], "https://api.ejemplo.com/api/salud/")
        self.assertEqual(primera.kwargs["timeout"], 90)
        self.assertEqual(primera.kwargs["headers"]["Authorization"], "Bearer secreto")
        self.assertEqual(primera.kwargs["headers"]["X-Rol-Activo"], "ADMIN")
        self.assertIn("APROBADO", reporte)

    def test_el_reporte_no_incluye_el_token(self):
        _, reporte = ejecutar("https://api.ejemplo.com", 5, 2, token="eyJ-token-secreto", sesion=self.sesion())

        self.assertNotIn("eyJ-token-secreto", reporte)

    def test_con_errores_del_servidor_el_veredicto_es_no_aprobado(self):
        resumen, reporte = ejecutar("https://api.ejemplo.com", 10, 2, sesion=self.sesion(503))

        self.assertFalse(resumen["aprobado"])
        self.assertIn("NO APROBADO", reporte)

    def test_main_guarda_el_reporte_y_devuelve_el_codigo_de_salida(self):
        with tempfile.TemporaryDirectory() as carpeta, patch(
            "scripts.prueba_carga.requests.Session", return_value=self.sesion()
        ), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NEXO_TOKEN", None)
            salida = os.path.join(carpeta, "reporte.md")

            codigo = main(["--url", "https://api.ejemplo.com", "--peticiones", "4",
                           "--concurrencia", "2", "--salida", salida])

            self.assertEqual(codigo, 0)
            with open(salida, encoding="utf-8") as archivo:
                self.assertIn("# Prueba de carga · HU-44.1b", archivo.read())


class EjecucionRealTests(LiveServerTestCase):
    """El script contra un servidor de Django real, con un token de verdad."""

    def setUp(self):
        self.usuario = Usuario.objects.create_user(
            "admin.carga@ejemplo.com", "ClaveSegura123",
            nombres="Ana", apellidos="Carga", afiliacion="Univalle", pais="Colombia",
        )
        UsuarioRol.objects.create(usuario=self.usuario, rol=Rol.objects.get(nombre=Rol.Nombre.ADMIN))
        # /api/salud/ consulta la versión de PostgreSQL, que no existe en SQLite.
        conexion = MagicMock()
        conexion.cursor.return_value.__enter__.return_value.fetchone.return_value = ["PostgreSQL 16"]
        parche = patch("core.views.connection", conexion)
        parche.start()
        self.addCleanup(parche.stop)

    def test_mide_los_endpoints_reales_con_sesion(self):
        token = str(RefreshToken.for_user(self.usuario).access_token)

        # Una petición a la vez: la base de pruebas es SQLite en memoria y no
        # soporta escrituras desde varios hilos (en Render sí hay concurrencia).
        resumen, reporte = ejecutar(self.live_server_url, 10, 1, token=token, rol="ADMIN")

        self.assertEqual(resumen["global"]["disponibilidad"], 100.0, resumen["por_endpoint"])
        self.assertTrue(resumen["aprobado"], reporte)
        dashboard = resumen["por_endpoint"]["/api/dashboard/admin/"]
        self.assertEqual(dashboard["codigos"], {"200": 2})
        # Sin edición vigente, el back responde 404: el servidor está disponible.
        self.assertIn("404", resumen["por_endpoint"]["/api/conferencias/vigente/"]["codigos"])
