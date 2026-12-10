"""
Pruebas de la versión corregida del artículo (HU-30).

Endpoint: POST /api/articulos/{id}/version-corregida/

Cubren (CP-27a y CP-27b del plan de pruebas):
  - Carga válida: 201, tipo CORRECCION, número siguiente, sin ruta privada.
  - Permisos: 401 sin token, 403 con otro rol o para otro autor, 404 si no existe.
  - Estado: solo APROBADO; cualquier otro estado responde 400 con el motivo.
  - Plazo: el instante exacto del límite se acepta; después, 400 con la fecha.
  - Avales: con un aval de presentación registrado ya no se puede reemplazar.
  - PDF: obligatorio, no vacío, .pdf, application/pdf, firma %PDF y <= 10 MB.
  - Supabase: si falla, 503 sin registro; si el registro falla, se borra
    el PDF recién subido (también si un jurado avaló mientras subía).
"""

from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from conferencias.models import Conferencia
from core.models import LineaTematica
from revisiones.models import Aval, Revision
from usuarios.models import Rol

from .models import Articulo, VersionArticulo
from .test_detalle_articulo import crear_usuario

RUTA = "articulos/1/corregido.pdf"
DIEZ_MB = 10 * 1024 * 1024


def archivo_pdf(tamano=20, nombre="corregido.pdf", mime="application/pdf"):
    """Archivo de prueba que empieza con la firma %PDF."""
    return SimpleUploadedFile(nombre, b"%PDF-" + b"x" * (tamano - 5), content_type=mime)


class VersionCorregidaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.otro_autor = crear_usuario("otro@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.sin_rol = crear_usuario("sin-rol@ejemplo.com")
        cls.jurado = crear_usuario("jurado@ejemplo.com", Rol.Nombre.COMITE)

    def setUp(self):
        # Postulación y revisión cerradas; corrección abierta 2 días más.
        ahora = timezone.now()
        hoy = timezone.localdate()
        self.conferencia = Conferencia.objects.create(
            nombre="Nexo 2027",
            limite_postulacion=ahora - timedelta(days=30),
            limite_revision=ahora - timedelta(days=10),
            limite_correccion=ahora + timedelta(days=2),
            limite_version_final=ahora + timedelta(days=10),
            fecha_inicio_evento=hoy + timedelta(days=20),
            fecha_fin_evento=hoy + timedelta(days=22),
        )
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
            estado=Articulo.Estado.APROBADO,
        )
        self.url = reverse("articulos:version-corregida", args=[self.articulo.pk])

    # ------------------------------------------------------------- Ayudas
    def subir(self, usuario=None, datos=None, rol=None):
        """POST como el usuario indicado (por defecto, el autor responsable)."""
        self.client.force_authenticate(user=usuario or self.autor)
        extra = {"HTTP_X_ROL_ACTIVO": rol} if rol else {}
        if datos is None:
            datos = {"archivo": archivo_pdf()}
        return self.client.post(self.url, datos, format="multipart", **extra)

    def crear_version(self, numero, tipo=VersionArticulo.Tipo.INICIAL):
        return VersionArticulo.objects.create(
            articulo=self.articulo, tipo=tipo, numero=numero,
            ruta_pdf=f"articulos/1/v{numero}.pdf", tamano_bytes=100,
        )

    def registrar_aval(self):
        """Un jurado ya registró su aval de presentación (HU-31)."""
        revision = Revision.objects.create(
            articulo=self.articulo, revisor=self.jurado,
            estado=Revision.Estado.COMPLETADA, decision=Revision.Decision.ACEPTADO,
            comentarios="Buen trabajo.", fecha_entrega=timezone.now(),
        )
        Aval.objects.create(
            revision=revision, tipo=Aval.Tipo.PRESENTACION,
            decision=Aval.Decision.OTORGADO, comentarios="Atendió las observaciones.",
        )

    def versiones(self):
        return VersionArticulo.objects.filter(articulo=self.articulo)

    # ------------------------------------------------ CP-27a: carga válida
    @patch("articulos.views.subir_pdf_articulo", return_value=RUTA)
    def test_el_autor_sube_la_correccion_con_el_numero_siguiente(self, subir):
        self.crear_version(1)
        self.crear_version(2)

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        version = self.versiones().get(numero=3)
        self.assertEqual(
            (version.tipo, version.ruta_pdf, version.nombre_archivo, version.tamano_bytes),
            (VersionArticulo.Tipo.CORRECCION, RUTA, "corregido.pdf", 20),
        )
        self.assertEqual((respuesta.data["tipo"], respuesta.data["numero"]), ("CORRECCION", 3))
        self.assertNotIn("ruta_pdf", respuesta.data)  # el bucket es privado
        subir.assert_called_once()

    @patch("articulos.views.subir_pdf_articulo", return_value=RUTA)
    def test_antes_del_primer_aval_puede_subir_otra_y_se_conservan_las_dos(self, subir):
        self.crear_version(1)

        self.assertEqual(self.subir().status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.subir().status_code, status.HTTP_201_CREATED)

        self.assertEqual(
            list(self.versiones().values_list("numero", "tipo")),
            [(1, "INICIAL"), (2, "CORRECCION"), (3, "CORRECCION")],
        )

    @patch("articulos.views.subir_pdf_articulo", return_value=RUTA)
    def test_acepta_un_pdf_de_exactamente_10_mb(self, subir):
        respuesta = self.subir(datos={"archivo": archivo_pdf(tamano=DIEZ_MB)})

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.versiones().get().tamano_bytes, DIEZ_MB)

    # ------------------------------------------------------------- Permisos
    def test_sin_token_responde_401(self):
        respuesta = self.client.post(self.url, {"archivo": archivo_pdf()}, format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_otro_rol_otro_autor_o_sin_rol_responden_403(self):
        for usuario in (self.comite, self.otro_autor, self.sin_rol):
            with self.subTest(usuario=usuario.correo):
                self.assertEqual(self.subir(usuario).status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.versiones().exists())

    def test_articulo_inexistente_responde_404(self):
        self.url = reverse("articulos:version-corregida", args=[999999])

        self.assertEqual(self.subir().status_code, status.HTTP_404_NOT_FOUND)

    # --------------------------------------------- CP-27b: estado y plazo
    @patch("articulos.views.subir_pdf_articulo")
    def test_solo_un_articulo_aprobado_recibe_la_correccion(self, subir):
        for estado in (
            Articulo.Estado.POSTULADO, Articulo.Estado.EN_REVISION, Articulo.Estado.RECHAZADO,
            Articulo.Estado.CON_AVAL_PRESENTACION, Articulo.Estado.NO_SELECCIONADO,
        ):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.subir()

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(
                    respuesta.data["detail"],
                    f"El artículo está {Articulo.Estado(estado).label.upper()}: solo un "
                    f"artículo APROBADO puede recibir la versión corregida.",
                )
        subir.assert_not_called()  # no se gasta espacio en Supabase
        self.assertFalse(self.versiones().exists())

    @patch("articulos.views.subir_pdf_articulo")
    def test_un_articulo_deshabilitado_no_recibe_la_correccion(self, subir):
        self.articulo.deshabilitar(self.comite, "No cumple la plantilla oficial.")

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("DESHABILITADO", respuesta.data["detail"])
        subir.assert_not_called()

    @patch("articulos.views.subir_pdf_articulo")
    def test_con_el_plazo_vencido_responde_400_con_la_fecha(self, subir):
        limite = timezone.now() - timedelta(seconds=1)
        Conferencia.objects.filter(pk=self.conferencia.pk).update(limite_correccion=limite)

        respuesta = self.subir()

        local = timezone.localtime(limite)
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            respuesta.data["detail"],
            f"El plazo de corrección de Nexo 2027 venció el {local:%d/%m/%Y} a las {local:%H:%M}.",
        )
        subir.assert_not_called()

    @patch("articulos.views.subir_pdf_articulo", return_value=RUTA)
    def test_el_instante_exacto_del_limite_todavia_se_acepta(self, subir):
        with patch("articulos.models.timezone.now", return_value=self.conferencia.limite_correccion):
            respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    # ------------------------------------------------------ Avales (HU-31)
    @patch("articulos.views.subir_pdf_articulo")
    def test_con_un_aval_registrado_ya_no_se_puede_reemplazar(self, subir):
        self.crear_version(1)
        self.crear_version(2, VersionArticulo.Tipo.CORRECCION)
        self.registrar_aval()

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("aval de presentación", respuesta.data["detail"])
        self.assertEqual(self.versiones().count(), 2)
        subir.assert_not_called()

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.subir_pdf_articulo")
    def test_si_un_jurado_avala_mientras_sube_se_rechaza_y_se_borra_el_pdf(self, subir, borrar):
        # Mientras el PDF sube a Supabase, un jurado registra su aval: la
        # revisión que se repite dentro del bloqueo lo detecta.
        def subir_y_avalar(*args):
            self.registrar_aval()
            return RUTA
        subir.side_effect = subir_y_avalar

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("aval de presentación", respuesta.data["detail"])
        borrar.assert_called_once_with(RUTA)
        self.assertFalse(self.versiones().exists())

    # ------------------------------------------------------- Archivo (PDF)
    @patch("articulos.views.subir_pdf_articulo")
    def test_rechaza_archivos_ausentes_vacios_o_que_no_son_pdf(self, subir):
        casos = {
            "sin archivo": {},
            "vacío": {"archivo": SimpleUploadedFile("vacio.pdf", b"", content_type="application/pdf")},
            "sin firma %PDF": {"archivo": SimpleUploadedFile("falso.pdf", b"texto", content_type="application/pdf")},
            "extensión .docx": {"archivo": archivo_pdf(nombre="corregido.docx")},
            "otro MIME": {"archivo": archivo_pdf(mime="application/octet-stream")},
            "más de 10 MB": {"archivo": archivo_pdf(tamano=DIEZ_MB + 1)},
        }
        for caso, datos in casos.items():
            with self.subTest(caso=caso):
                respuesta = self.subir(datos=datos)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("archivo", respuesta.data)
        subir.assert_not_called()
        self.assertFalse(self.versiones().exists())

    # ------------------------------------------------------------- Supabase
    @patch("articulos.views.subir_pdf_articulo", side_effect=RuntimeError("Supabase caído"))
    def test_si_supabase_falla_responde_503_sin_registrar(self, subir):
        # assertLogs: el error técnico queda en el log del servidor, no en la respuesta.
        with self.assertLogs("articulos.views", level="ERROR"):
            respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertFalse(self.versiones().exists())

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.registrar_version_corregida", side_effect=IntegrityError("duplicado"))
    @patch("articulos.views.subir_pdf_articulo", return_value=RUTA)
    def test_si_otra_carga_gana_el_numero_se_borra_el_pdf_nuevo(self, subir, registrar, borrar):
        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("al mismo tiempo", respuesta.data["detail"])
        borrar.assert_called_once_with(RUTA)
        self.assertFalse(self.versiones().exists())