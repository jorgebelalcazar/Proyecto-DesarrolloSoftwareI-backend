"""Pruebas del endpoint y registro de la versión corregida (HU-30)."""

from datetime import timedelta
from unittest.mock import patch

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

from .models import Articulo, VersionArticulo


class VersionCorregidaTests(TestCase):
    """Cubre permisos, reglas de negocio, PDF y persistencia de HU-30."""

    def setUp(self):
        ahora = timezone.now()
        self.autor = self.crear_usuario("autor-hu30@ejemplo.com", Rol.Nombre.AUTOR)
        self.otro_autor = self.crear_usuario("otro-hu30@ejemplo.com", Rol.Nombre.AUTOR)
        self.comite = self.crear_usuario("comite-hu30@ejemplo.com", Rol.Nombre.COMITE)
        self.sin_rol = self.crear_usuario("sin-rol-hu30@ejemplo.com")
        self.conferencia = Conferencia.objects.create(
            nombre="Nexo HU-30",
            limite_postulacion=ahora - timedelta(days=30),
            limite_revision=ahora - timedelta(days=10),
            limite_correccion=ahora + timedelta(days=2),
            limite_version_final=ahora + timedelta(days=10),
            fecha_inicio_evento=timezone.localdate() + timedelta(days=20),
            fecha_fin_evento=timezone.localdate() + timedelta(days=22),
        )
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor,
            titulo="Artículo corregido",
            resumen="Resumen de prueba.",
            palabras_clave="prueba",
            estado=Articulo.Estado.APROBADO,
        )
        self.client = APIClient()
        self.url = reverse("articulos:version-corregida", args=[self.articulo.id])
        self.ruta = f"articulos/{self.articulo.id}/hu30-corregido.pdf"

    def crear_usuario(self, correo, *roles):
        """Crea un usuario de prueba con los roles indicados."""
        usuario = Usuario.objects.create_user(
            correo, "ClaveSegura123", nombres="Ana", apellidos="Prueba",
            afiliacion="Universidad del Valle", pais="Colombia",
        )
        for rol in roles:
            usuario.asignar_rol(rol)
        return usuario

    def archivo_pdf(self, tamano=20, nombre="corregido.pdf", mime="application/pdf"):
        """Construye un archivo de prueba que empieza con la firma PDF."""
        return SimpleUploadedFile(nombre, b"%PDF-" + b"x" * (tamano - 5), content_type=mime)

    @patch("articulos.views.subir_pdf_articulo")
    def test_autor_propietario_carga_y_numera_version_corregida(self, subir):
        """Un PDF válido se almacena y se registra después de versiones previas."""
        subir.return_value = self.ruta
        VersionArticulo.objects.create(
            articulo=self.articulo, tipo=VersionArticulo.Tipo.INICIAL, numero=1,
            ruta_pdf="articulos/1/inicial.pdf", tamano_bytes=100,
        )
        VersionArticulo.objects.create(
            articulo=self.articulo, tipo=VersionArticulo.Tipo.CORRECCION, numero=2,
            ruta_pdf="articulos/1/correccion-anterior.pdf", tamano_bytes=120,
        )
        self.client.force_authenticate(self.autor)

        respuesta = self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        version = VersionArticulo.objects.get(articulo=self.articulo, numero=3)
        self.assertEqual(version.tipo, VersionArticulo.Tipo.CORRECCION)
        self.assertEqual(version.ruta_pdf, self.ruta)
        self.assertEqual(version.nombre_archivo, "corregido.pdf")
        self.assertEqual(respuesta.data["tipo"], VersionArticulo.Tipo.CORRECCION)
        self.assertNotIn("ruta_pdf", respuesta.data)
        subir.assert_called_once()

    def test_requiere_autenticacion_y_rol_autor(self):
        """La ruta rechaza usuarios anónimos, roles incorrectos y rol ausente."""
        self.assertEqual(
            self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.client.force_authenticate(self.comite)
        self.assertEqual(
            self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.client.force_authenticate(self.sin_rol)
        self.assertEqual(
            self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_otro_autor_recibe_403(self):
        """Un autor no puede adjuntar una versión al artículo de otro usuario."""
        self.client.force_authenticate(self.otro_autor)
        respuesta = self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart")
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_articulo_inexistente_responde_404(self):
        """Un artículo inexistente no llega al servicio de almacenamiento."""
        self.client.force_authenticate(self.autor)
        url = reverse("articulos:version-corregida", args=[999999])
        self.assertEqual(
            self.client.post(url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_estado_no_aprobado_responde_400(self):
        """Los artículos postulados y rechazados no reciben correcciones."""
        self.client.force_authenticate(self.autor)
        for estado in (Articulo.Estado.POSTULADO, Articulo.Estado.RECHAZADO):
            with self.subTest(estado=estado):
                self.articulo.estado = estado
                self.articulo.save(update_fields=["estado"])
                respuesta = self.client.post(
                    self.url, {"archivo": self.archivo_pdf()}, format="multipart"
                )
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())
        self.articulo.estado = Articulo.Estado.APROBADO
        self.articulo.save(update_fields=["estado"])

    def test_plazo_vencido_responde_400(self):
        """El plazo vencido bloquea la carga antes de hablar con Supabase."""
        self.client.force_authenticate(self.autor)
        self.conferencia.limite_correccion = timezone.now() - timedelta(seconds=1)
        self.conferencia.save(update_fields=["limite_correccion"])
        respuesta = self.client.post(
            self.url, {"archivo": self.archivo_pdf()}, format="multipart"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("articulos.views.timezone.now")
    def test_fecha_igual_al_limite_es_valida(self, ahora):
        """La igualdad con el límite se acepta tal como define el criterio."""
        ahora.return_value = self.conferencia.limite_correccion
        self.client.force_authenticate(self.autor)
        with patch("articulos.views.subir_pdf_articulo", return_value=self.ruta):
            respuesta = self.client.post(
                self.url, {"archivo": self.archivo_pdf()}, format="multipart"
            )
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    def test_archivo_obligatorio_no_vacio_pdf_y_maximo_10mb(self):
        """Valida presencia, contenido, MIME y tamaño en el servidor."""
        self.client.force_authenticate(self.autor)
        casos_invalidos = [
            {},
            {"archivo": SimpleUploadedFile("vacio.pdf", b"", content_type="application/pdf")},
            {"archivo": SimpleUploadedFile("falso.pdf", b"texto plano", content_type="application/pdf")},
            {"archivo": self.archivo_pdf(nombre="archivo.docx")},
            {"archivo": self.archivo_pdf(mime="application/octet-stream")},
            {"archivo": self.archivo_pdf(tamano=10 * 1024 * 1024 + 1)},
        ]
        for datos in casos_invalidos:
            with self.subTest(datos=bool(datos)):
                respuesta = self.client.post(self.url, datos, format="multipart")
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    @patch("articulos.views.subir_pdf_articulo")
    def test_acepta_pdf_de_exactamente_10mb(self, subir):
        """El límite inclusivo de 10 MB también se admite para correcciones."""
        subir.return_value = self.ruta
        self.client.force_authenticate(self.autor)
        respuesta = self.client.post(
            self.url,
            {"archivo": self.archivo_pdf(tamano=10 * 1024 * 1024)},
            format="multipart",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(VersionArticulo.objects.get(articulo=self.articulo).tamano_bytes, 10 * 1024 * 1024)

    @patch("articulos.views.subir_pdf_articulo", side_effect=RuntimeError("caído"))
    def test_fallo_de_supabase_no_registra_version(self, subir):
        """Un fallo de almacenamiento responde 503 sin crear un registro."""
        self.client.force_authenticate(self.autor)
        respuesta = self.client.post(
            self.url, {"archivo": self.archivo_pdf()}, format="multipart"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.registrar_version_corregida", side_effect=IntegrityError("fallo db"))
    @patch("articulos.views.subir_pdf_articulo")
    def test_fallo_de_registro_borra_solo_el_archivo_nuevo(self, subir, registrar, borrar):
        """Una colisión de registro activa la compensación del objeto recién cargado."""
        subir.return_value = self.ruta
        self.client.force_authenticate(self.autor)
        respuesta = self.client.post(
            self.url, {"archivo": self.archivo_pdf()}, format="multipart"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        borrar.assert_called_once_with(self.ruta)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())
