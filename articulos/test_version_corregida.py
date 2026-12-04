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
        """Prepara usuarios, conferencia, artículo y cliente para cada caso."""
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
        # Preparar: dejar versiones anteriores para comprobar numeración global.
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

        # Ejecutar: enviar un PDF correcto con el rol de autor responsable.
        respuesta = self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart")

        # Verificar: respuesta, tipo, siguiente número y ausencia de ruta privada.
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
        # Preparar: dejar al cliente sin una sesión autenticada.
        # Ejecutar: enviar una carga sin token.
        # Verificar: recibir 401.
        self.assertEqual(
            self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        # Ejecutar: probar con un rol COMITE que no está autorizado.
        self.client.force_authenticate(self.comite)
        # Verificar: recibir 403.
        self.assertEqual(
            self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        # Ejecutar: probar con un usuario autenticado que no tiene rol.
        self.client.force_authenticate(self.sin_rol)
        # Verificar: recibir 403.
        self.assertEqual(
            self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_otro_autor_recibe_403(self):
        """Un autor no puede adjuntar una versión al artículo de otro usuario."""
        # Preparar: autenticar a un autor distinto del responsable.
        self.client.force_authenticate(self.otro_autor)
        # Ejecutar: intentar adjuntar un PDF al artículo ajeno.
        respuesta = self.client.post(self.url, {"archivo": self.archivo_pdf()}, format="multipart")
        # Verificar: negar el acceso al recurso.
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_articulo_inexistente_responde_404(self):
        """Un artículo inexistente no llega al servicio de almacenamiento."""
        # Preparar: usar un autor autenticado y un identificador inexistente.
        self.client.force_authenticate(self.autor)
        url = reverse("articulos:version-corregida", args=[999999])
        # Ejecutar: enviar la carga al identificador inexistente.
        # Verificar: recibir 404.
        self.assertEqual(
            self.client.post(url, {"archivo": self.archivo_pdf()}, format="multipart").status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_estado_no_aprobado_responde_400(self):
        """Los artículos postulados y rechazados no reciben correcciones."""
        # Preparar: autenticar al responsable del artículo.
        self.client.force_authenticate(self.autor)
        for estado in (Articulo.Estado.POSTULADO, Articulo.Estado.RECHAZADO):
            with self.subTest(estado=estado):
                self.articulo.estado = estado
                self.articulo.save(update_fields=["estado"])
                # Ejecutar: intentar la carga mientras el estado no es aprobado.
                respuesta = self.client.post(
                    self.url, {"archivo": self.archivo_pdf()}, format="multipart"
                )
                # Verificar: responder 400 y no crear una versión.
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())
        self.articulo.estado = Articulo.Estado.APROBADO
        self.articulo.save(update_fields=["estado"])

    def test_plazo_vencido_responde_400(self):
        """El plazo vencido bloquea la carga antes de hablar con Supabase."""
        # Preparar: cerrar el plazo de corrección.
        self.client.force_authenticate(self.autor)
        self.conferencia.limite_correccion = timezone.now() - timedelta(seconds=1)
        self.conferencia.save(update_fields=["limite_correccion"])
        # Ejecutar: intentar adjuntar un PDF con el plazo vencido.
        respuesta = self.client.post(
            self.url, {"archivo": self.archivo_pdf()}, format="multipart"
        )
        # Verificar: recibir 400.
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("articulos.views.timezone.now")
    def test_fecha_igual_al_limite_es_valida(self, ahora):
        """La igualdad con el límite se acepta tal como define el criterio."""
        # Preparar: fijar la hora actual exactamente en el límite.
        ahora.return_value = self.conferencia.limite_correccion
        self.client.force_authenticate(self.autor)
        # Ejecutar: enviar un PDF válido en el instante límite.
        with patch("articulos.views.subir_pdf_articulo", return_value=self.ruta):
            respuesta = self.client.post(
                self.url, {"archivo": self.archivo_pdf()}, format="multipart"
            )
        # Verificar: admitir la carga.
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    def test_archivo_obligatorio_no_vacio_pdf_y_maximo_10mb(self):
        """Valida presencia, contenido, MIME y tamaño en el servidor."""
        # Preparar: agrupar archivos ausentes o inválidos.
        self.client.force_authenticate(self.autor)
        casos_invalidos = [
            {},
            {"archivo": SimpleUploadedFile("vacio.pdf", b"", content_type="application/pdf")},
            {"archivo": SimpleUploadedFile("falso.pdf", b"texto plano", content_type="application/pdf")},
            {"archivo": self.archivo_pdf(nombre="archivo.docx")},
            {"archivo": self.archivo_pdf(mime="application/octet-stream")},
            {"archivo": self.archivo_pdf(tamano=10 * 1024 * 1024 + 1)},
        ]
        # Ejecutar: enviar cada caso inválido.
        for datos in casos_invalidos:
            with self.subTest(datos=bool(datos)):
                respuesta = self.client.post(self.url, datos, format="multipart")
                # Verificar: todos los archivos inválidos reciben 400.
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        # Verificar: ninguna solicitud creó una versión.
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    @patch("articulos.views.subir_pdf_articulo")
    def test_acepta_pdf_de_exactamente_10mb(self, subir):
        """El límite inclusivo de 10 MB también se admite para correcciones."""
        # Preparar: configurar el almacenamiento simulado y autenticar al autor.
        subir.return_value = self.ruta
        self.client.force_authenticate(self.autor)
        # Ejecutar: enviar un archivo de exactamente 10 MiB.
        respuesta = self.client.post(
            self.url,
            {"archivo": self.archivo_pdf(tamano=10 * 1024 * 1024)},
            format="multipart",
        )
        # Verificar: aceptar y registrar el tamaño real del archivo.
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(VersionArticulo.objects.get(articulo=self.articulo).tamano_bytes, 10 * 1024 * 1024)

    @patch("articulos.views.subir_pdf_articulo", side_effect=RuntimeError("caído"))
    def test_fallo_de_supabase_no_registra_version(self, subir):
        """Un fallo de almacenamiento responde 503 sin crear un registro."""
        # Preparar: simular que Storage está caído.
        self.client.force_authenticate(self.autor)
        # Ejecutar: intentar subir el PDF.
        respuesta = self.client.post(
            self.url, {"archivo": self.archivo_pdf()}, format="multipart"
        )
        # Verificar: responder 503 y dejar la base de datos sin versión.
        self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.registrar_version_corregida", side_effect=IntegrityError("fallo db"))
    @patch("articulos.views.subir_pdf_articulo")
    def test_fallo_de_registro_borra_solo_el_archivo_nuevo(self, subir, registrar, borrar):
        """Una colisión de registro activa la compensación del objeto recién cargado."""
        # Preparar: simular carga exitosa y fallo de persistencia.
        subir.return_value = self.ruta
        self.client.force_authenticate(self.autor)
        # Ejecutar: solicitar la creación de la versión corregida.
        respuesta = self.client.post(
            self.url, {"archivo": self.archivo_pdf()}, format="multipart"
        )
        # Verificar: informar el conflicto, borrar la ruta nueva y no guardar filas.
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        borrar.assert_called_once_with(self.ruta)
        self.assertFalse(VersionArticulo.objects.filter(articulo=self.articulo).exists())
