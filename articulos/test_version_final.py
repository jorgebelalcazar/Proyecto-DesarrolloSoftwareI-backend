"""Pruebas del endpoint de carga dual de la versión final (HU-32)."""

from datetime import timedelta
from unittest.mock import ANY, MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol, Usuario

from .almacenamiento import subir_pdf_publicacion
from .models import Articulo, VersionArticulo


class VersionFinalTests(TestCase):
    """Verifica validaciones, permisos y consistencia de los dos documentos."""

    def setUp(self):
        """Prepara usuarios, artículo avalado y la ruta multipart."""
        ahora = timezone.now()
        self.autor = self.crear_usuario("autor-hu32@ejemplo.com", Rol.Nombre.AUTOR)
        self.otro_autor = self.crear_usuario("otro-hu32@ejemplo.com", Rol.Nombre.AUTOR)
        self.comite = self.crear_usuario("comite-hu32@ejemplo.com", Rol.Nombre.COMITE)
        self.conferencia = Conferencia.objects.create(
            nombre="Nexo HU-32",
            limite_postulacion=ahora - timedelta(days=30),
            limite_revision=ahora - timedelta(days=20),
            limite_correccion=ahora - timedelta(days=10),
            limite_version_final=ahora + timedelta(days=10),
            fecha_inicio_evento=timezone.localdate() + timedelta(days=20),
            fecha_fin_evento=timezone.localdate() + timedelta(days=22),
        )
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor,
            titulo="Artículo final",
            resumen="Resumen de prueba.",
            palabras_clave="prueba",
            estado=Articulo.Estado.CON_AVAL_PRESENTACION,
        )
        self.client = APIClient()
        self.url = reverse("articulos:version-final", args=[self.articulo.id])
        self.ruta_final = f"articulos/{self.articulo.id}/final/final-uuid.pdf"
        self.ruta_copyright = f"articulos/{self.articulo.id}/copyright/copyright-uuid.pdf"

    @staticmethod
    def crear_usuario(correo, *roles):
        """Crea una cuenta de prueba y le asigna los roles indicados."""
        usuario = Usuario.objects.create_user(
            correo, "ClaveSegura123", nombres="Ana", apellidos="Prueba",
            afiliacion="Universidad del Valle", pais="Colombia",
        )
        for rol in roles:
            usuario.asignar_rol(rol)
        return usuario

    @staticmethod
    def pdf(nombre="archivo.pdf", tamano=20, contenido=None, mime="application/pdf"):
        """Construye un archivo multipart con la firma PDF válida por defecto."""
        contenido = contenido if contenido is not None else b"%PDF-" + b"x" * (tamano - 5)
        return SimpleUploadedFile(nombre, contenido, content_type=mime)

    def datos_validos(self):
        """Devuelve dos archivos válidos nuevos para cada petición."""
        return {
            "pdf_final": self.pdf("publicacion.pdf"),
            "pdf_copyright": self.pdf("cesion.pdf"),
        }

    def autenticar(self, usuario=None, rol="AUTOR"):
        """Autentica y envía el rol activo exigido por el contrato."""
        self.client.force_authenticate(usuario or self.autor)
        self.client.credentials(HTTP_X_ROL_ACTIVO=rol)

    @patch("articulos.views.subir_pdf_publicacion")
    def test_autor_carga_y_registra_los_dos_pdf(self, subir):
        """La carga válida guarda dos rutas separadas en una única versión final."""
        subir.side_effect = [self.ruta_final, self.ruta_copyright]
        self.autenticar()

        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        version = VersionArticulo.objects.get(articulo=self.articulo)
        self.assertEqual(version.tipo, VersionArticulo.Tipo.FINAL)
        self.assertEqual(version.ruta_pdf, self.ruta_final)
        self.assertEqual(version.ruta_copyright, self.ruta_copyright)
        self.assertEqual(version.nombre_archivo, "publicacion.pdf")
        self.assertEqual(version.nombre_copyright, "cesion.pdf")
        self.assertEqual(version.tamano_bytes, 20)
        self.assertEqual(version.tamano_copyright_bytes, 20)
        self.assertNotIn("ruta_pdf", respuesta.data)
        self.assertNotIn("ruta_copyright", respuesta.data)
        subir.assert_any_call(self.articulo.id, "final", ANY)
        subir.assert_any_call(self.articulo.id, "copyright", ANY)

    def test_archivos_ausentes_y_cada_archivo_faltante_responden_400(self):
        """Los dos campos son obligatorios, incluso cuando solo falta uno."""
        self.autenticar()
        casos = [
            {},
            {"pdf_final": self.pdf("final.pdf")},
            {"pdf_copyright": self.pdf("copyright.pdf")},
        ]
        for datos in casos:
            with self.subTest(campos=sorted(datos)):
                respuesta = self.client.post(self.url, datos, format="multipart")
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    def test_docx_y_firma_pdf_invalida_responden_400(self):
        """La extensión, el MIME y la firma binaria se validan en backend."""
        self.autenticar()
        casos = [
            {**self.datos_validos(), "pdf_final": self.pdf("final.docx")},
            {**self.datos_validos(), "pdf_copyright": self.pdf("cesion.docx")},
            {**self.datos_validos(), "pdf_final": self.pdf(contenido=b"DOCX falso")},
            {**self.datos_validos(), "pdf_copyright": self.pdf(contenido=b"DOCX falso")},
        ]
        for datos in casos:
            with self.subTest(nombre=datos["pdf_final"].name):
                respuesta = self.client.post(self.url, datos, format="multipart")
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    def test_rechaza_cada_pdf_mayor_a_10_mib(self):
        """El máximo se aplica de forma independiente a ambos documentos."""
        self.autenticar()
        limite_superado = 10 * 1024 * 1024 + 1
        for campo in ("pdf_final", "pdf_copyright"):
            datos = self.datos_validos()
            datos[campo] = self.pdf(f"{campo}.pdf", tamano=limite_superado)
            with self.subTest(campo=campo):
                respuesta = self.client.post(self.url, datos, format="multipart")
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("articulos.views.subir_pdf_publicacion")
    def test_acepta_dos_pdf_de_exactamente_10_mib(self, subir):
        """El límite de 10 MiB es inclusivo para cada archivo."""
        subir.side_effect = [self.ruta_final, self.ruta_copyright]
        self.autenticar()
        datos = {
            "pdf_final": self.pdf("final.pdf", tamano=10 * 1024 * 1024),
            "pdf_copyright": self.pdf("copyright.pdf", tamano=10 * 1024 * 1024),
        }

        respuesta = self.client.post(self.url, datos, format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        version = VersionArticulo.objects.get(articulo=self.articulo)
        self.assertEqual(version.tamano_bytes, 10 * 1024 * 1024)
        self.assertEqual(version.tamano_copyright_bytes, 10 * 1024 * 1024)

    @patch("articulos.views.subir_pdf_publicacion")
    def test_no_permite_registrar_una_segunda_version_final(self, subir):
        """El registro y la restricción única evitan duplicar la publicación."""
        subir.side_effect = [self.ruta_final, self.ruta_copyright]
        self.autenticar()
        primera = self.client.post(self.url, self.datos_validos(), format="multipart")
        self.assertEqual(primera.status_code, status.HTTP_201_CREATED)
        subir.reset_mock()

        segunda = self.client.post(self.url, self.datos_validos(), format="multipart")

        self.assertEqual(segunda.status_code, status.HTTP_400_BAD_REQUEST)
        subir.assert_not_called()
        self.assertEqual(
            VersionArticulo.objects.filter(articulo=self.articulo, tipo="FINAL").count(), 1
        )

    @patch("articulos.almacenamiento._bucket")
    def test_storage_usa_carpetas_separadas_y_nombres_aleatorios(self, obtener_bucket):
        """Los dos documentos van al bucket privado con UUID y nunca colisionan."""
        bucket = MagicMock()
        obtener_bucket.return_value = bucket

        ruta_final = subir_pdf_publicacion(self.articulo.id, "final", self.pdf("../../x.pdf"))
        ruta_copyright = subir_pdf_publicacion(
            self.articulo.id, "copyright", self.pdf("../../x.pdf")
        )

        self.assertRegex(ruta_final, rf"^articulos/{self.articulo.id}/final/[0-9a-f-]+\.pdf$")
        self.assertRegex(
            ruta_copyright, rf"^articulos/{self.articulo.id}/copyright/[0-9a-f-]+\.pdf$"
        )
        self.assertNotEqual(ruta_final, ruta_copyright)
        self.assertEqual(bucket.upload.call_count, 2)

    @patch("articulos.almacenamiento._bucket")
    def test_storage_limpia_una_subida_ambigua(self, obtener_bucket):
        """Si Storage falla durante la petición, se intenta borrar la ruta UUID."""
        bucket = MagicMock()
        bucket.upload.side_effect = RuntimeError("respuesta ambigua")
        obtener_bucket.return_value = bucket

        with self.assertRaises(RuntimeError):
            subir_pdf_publicacion(self.articulo.id, "final", self.pdf("final.pdf"))

        ruta_intentada = bucket.upload.call_args.kwargs["path"]
        self.assertIn(f"articulos/{self.articulo.id}/final/", ruta_intentada)
        bucket.remove.assert_called_once_with([ruta_intentada])

    def test_estado_distinto_del_avalado_responde_400(self):
        """Solo un artículo CON AVAL PARA PRESENTACIÓN puede recibir los archivos."""
        self.autenticar()
        self.articulo.estado = Articulo.Estado.APROBADO
        self.articulo.save(update_fields=["estado"])

        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    def test_autenticacion_y_rol_activo_responden_401_y_403(self):
        """El endpoint exige token, rol AUTOR activo y propiedad del artículo."""
        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")
        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

        self.autenticar(self.comite, rol="COMITE")
        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

        self.autenticar(self.autor, rol="COMITE")
        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

        self.autenticar(self.otro_autor)
        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.subir_pdf_publicacion")
    def test_fallo_al_subir_copyright_limpia_el_pdf_final(self, subir, eliminar):
        """El primer objeto se elimina si falla la subida del segundo."""
        subir.side_effect = [self.ruta_final, RuntimeError("storage")]
        self.autenticar()

        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        eliminar.assert_called_once_with(self.ruta_final)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.VersionArticulo.objects.create", side_effect=IntegrityError("db"))
    @patch("articulos.views.subir_pdf_publicacion")
    def test_fallo_de_base_limpia_los_dos_objetos(self, subir, crear, eliminar):
        """Un error al guardar las referencias activa la limpieza compensatoria."""
        subir.side_effect = [self.ruta_final, self.ruta_copyright]
        self.autenticar()

        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            [llamada.args[0] for llamada in eliminar.call_args_list],
            [self.ruta_final, self.ruta_copyright],
        )
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.VersionArticulo.objects.create", side_effect=RuntimeError("db"))
    @patch("articulos.views.subir_pdf_publicacion")
    def test_error_interno_de_base_responde_500_y_limpia_archivos(
        self, subir, crear, eliminar
    ):
        """Un fallo inesperado de base de datos no se expone y limpia Storage."""
        subir.side_effect = [self.ruta_final, self.ruta_copyright]
        self.autenticar()

        respuesta = self.client.post(self.url, self.datos_validos(), format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(eliminar.call_count, 2)
        self.assertNotIn("db", str(respuesta.data))
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())
