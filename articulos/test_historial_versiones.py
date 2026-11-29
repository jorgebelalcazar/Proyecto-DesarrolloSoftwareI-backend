"""
Pruebas del historial de versiones del PDF de un artículo (HU-24).

Endpoint: GET /api/articulos/{id}/versiones/

Cubren el caso de prueba CP-20 de la subtarea de QA HU-24.3a:
  - un artículo con varias entregas muestra v3, v2 y v1 en orden descendente,
    y cada enlace corresponde a su propia versión.
Y además: datos de cada versión, versión vigente, quién puede consultar,
una sola llamada a Supabase para todos los enlaces, artículo sin PDF y
Supabase caído.

Las pruebas NO se conectan con Supabase: la firma de enlaces se reemplaza
con unittest.mock.patch.
"""

from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from core.models import LineaTematica
from usuarios.models import Rol

from .almacenamiento import VIGENCIA_URL_FIRMADA_SEGUNDOS, crear_urls_firmadas_pdf
from .models import Articulo, VersionArticulo
from .test_cargar_pdf import crear_conferencia, crear_usuario


def urls_falsas(rutas):
    """Reemplazo de crear_urls_firmadas_pdf: un enlace distinto por ruta."""
    return {ruta: f"https://supabase.test/firmado/{ruta}?token=x" for ruta in rutas}


# El nombre que se reemplaza es el que usa la vista: "articulos.views.<función>".
@patch("articulos.views.crear_urls_firmadas_pdf", side_effect=urls_falsas)
class HistorialVersionesTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.otro_autor = crear_usuario("otro@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        cls.articulo = Articulo.objects.create(
            conferencia=crear_conferencia(),
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=cls.autor, titulo="Redes neuronales en el agro",
            resumen="Monitoreo de cultivos.", palabras_clave="IA, agro",
        )
        for numero in (1, 2, 3):
            VersionArticulo.objects.create(
                articulo=cls.articulo, tipo=VersionArticulo.Tipo.INICIAL, numero=numero,
                ruta_pdf=f"articulos/{cls.articulo.id}/v{numero}.pdf",
                nombre_archivo=f"manuscrito v{numero}.pdf", tamano_bytes=1000 * numero,
            )

    def setUp(self):
        self.url = reverse("articulos:versiones", args=[self.articulo.id])
        self.client.force_authenticate(user=self.autor)

    def consultar(self, url=None):
        return self.client.get(url or self.url)

    # ------------------------------------- CP-20: orden y enlace correcto
    def test_cp20_versiones_en_orden_descendente(self, firmar):
        respuesta = self.consultar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual([v["numero"] for v in respuesta.data], [3, 2, 1])

    def test_cp20_cada_enlace_corresponde_a_su_version(self, firmar):
        respuesta = self.consultar()

        for version in respuesta.data:
            self.assertIn(f"/v{version['numero']}.pdf", version["url"])
            self.assertEqual(version["vence_en_segundos"], VIGENCIA_URL_FIRMADA_SEGUNDOS)

    def test_solo_la_mas_reciente_es_la_vigente(self, firmar):
        respuesta = self.consultar()

        self.assertEqual([v["vigente"] for v in respuesta.data], [True, False, False])

    def test_cada_version_trae_sus_datos_sin_la_ruta_privada(self, firmar):
        version = self.consultar().data[0]

        self.assertEqual(
            set(version),
            {
                "id", "articulo", "tipo", "tipo_nombre", "numero", "nombre_archivo",
                "tamano_bytes", "fecha_subida", "vigente", "url", "vence_en_segundos",
            },
        )
        self.assertEqual(version["nombre_archivo"], "manuscrito v3.pdf")
        self.assertEqual(version["tamano_bytes"], 3000)
        self.assertEqual(version["tipo_nombre"], "Inicial")

    def test_la_fecha_sale_en_hora_de_colombia(self, firmar):
        fecha = self.consultar().data[0]["fecha_subida"]

        self.assertTrue(fecha.endswith("-05:00"), fecha)

    # --------------------------------------- Rendimiento (criterio 3)
    def test_firma_todos_los_enlaces_en_una_sola_llamada(self, firmar):
        self.consultar()

        firmar.assert_called_once()
        self.assertEqual(
            sorted(firmar.call_args.args[0]),
            [f"articulos/{self.articulo.id}/v{n}.pdf" for n in (1, 2, 3)],
        )

    # ----------------------------------------- Quién consulta (criterio 1)
    def test_comite_y_admin_consultan_cualquier_articulo(self, firmar):
        for usuario in (self.comite, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.consultar().status_code, status.HTTP_200_OK)

    def test_otro_autor_recibe_403(self, firmar):
        self.client.force_authenticate(user=self.otro_autor)

        respuesta = self.consultar()

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        firmar.assert_not_called()

    def test_sin_token_devuelve_401(self, firmar):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.consultar().status_code, status.HTTP_401_UNAUTHORIZED)

    def test_articulo_inexistente_devuelve_404(self, firmar):
        url = reverse("articulos:versiones", args=[99999])
        self.assertEqual(self.consultar(url).status_code, status.HTTP_404_NOT_FOUND)

    def test_el_comite_sigue_sin_poder_subir_versiones(self, firmar):
        self.client.force_authenticate(user=self.comite)

        respuesta = self.client.post(self.url, {}, format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    # ---------------------------------------------------- Casos especiales
    def test_articulo_sin_pdf_devuelve_lista_vacia(self, firmar):
        sin_pdf = Articulo.objects.create(
            conferencia=self.articulo.conferencia, linea_tematica=self.articulo.linea_tematica,
            autor_responsable=self.autor, titulo="Sin PDF", resumen="R.", palabras_clave="IA",
        )

        respuesta = self.consultar(reverse("articulos:versiones", args=[sin_pdf.id]))

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data, [])

    def test_si_supabase_falla_el_historial_sale_sin_enlaces(self, firmar):
        firmar.side_effect = OSError("sin conexión")

        with self.assertLogs("articulos.views", level="ERROR"):
            respuesta = self.consultar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual([v["numero"] for v in respuesta.data], [3, 2, 1])
        self.assertTrue(all(v["url"] is None for v in respuesta.data))
        self.assertTrue(all(v["vence_en_segundos"] is None for v in respuesta.data))


@override_settings(
    SUPABASE_URL="https://proyecto.supabase.co",
    SUPABASE_SERVICE_ROLE_KEY="llave-de-prueba",
    SUPABASE_STORAGE_BUCKET="articulos",
)
@patch("supabase.create_client")
class FirmaEnLoteTests(TestCase):
    """Servicio crear_urls_firmadas_pdf (HU-24.1b), sin conectarse a Supabase."""

    def test_firma_varias_rutas_en_una_llamada(self, create_client):
        bucket = MagicMock()
        bucket.create_signed_urls.return_value = [
            {"path": "a.pdf", "signedURL": "https://s/a?token=1", "error": None},
            {"path": "b.pdf", "signedURL": "https://s/b?token=2", "error": None},
        ]
        create_client.return_value.storage.from_.return_value = bucket

        urls = crear_urls_firmadas_pdf(["a.pdf", "b.pdf"])

        bucket.create_signed_urls.assert_called_once_with(
            ["a.pdf", "b.pdf"], VIGENCIA_URL_FIRMADA_SEGUNDOS
        )
        self.assertEqual(urls, {"a.pdf": "https://s/a?token=1", "b.pdf": "https://s/b?token=2"})

    def test_ruta_que_supabase_no_pudo_firmar_queda_en_none(self, create_client):
        bucket = MagicMock()
        bucket.create_signed_urls.return_value = [
            {"path": "a.pdf", "signedURL": "https://s/a?token=1", "error": None},
            {"path": "borrado.pdf", "signedURL": "", "error": "Object not found"},
        ]
        create_client.return_value.storage.from_.return_value = bucket

        urls = crear_urls_firmadas_pdf(["a.pdf", "borrado.pdf"])

        self.assertIsNone(urls["borrado.pdf"])

    def test_sin_rutas_no_llama_a_supabase(self, create_client):
        self.assertEqual(crear_urls_firmadas_pdf([]), {})
        create_client.assert_not_called()