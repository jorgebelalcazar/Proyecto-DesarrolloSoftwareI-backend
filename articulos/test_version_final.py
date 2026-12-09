"""
Pruebas de la versión final y el copyright del artículo (HU-32).

Endpoint: POST /api/articulos/{id}/version-final/

Cubren (CP-29a y CP-29b del plan de pruebas):
  - Carga válida: 201, una versión FINAL con los dos archivos, número
    siguiente y sin rutas privadas en la respuesta.
  - Permisos: 401 sin token, 403 con otro rol o para otro autor, 404 si no existe.
  - Estado: solo CON_AVAL_PRESENTACION; cualquier otro responde 400.
  - Plazo: el instante exacto del límite se acepta; después, 400 con la fecha.
  - Avales: con un aval de PUBLICACIÓN ya no se puede reemplazar (los de
    presentación no cuentan); antes del primero sí.
  - Archivos: los dos obligatorios; cada uno .pdf, application/pdf, %PDF y <= 10 MB.
  - Supabase: carpetas "final" y "copyright"; si falla, 503 sin registro y
    sin archivos sueltos; si el registro falla, se borran los dos PDF.
  - Base de datos: solo la versión FINAL tiene copyright, y completo.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from conferencias.models import Conferencia
from core.models import LineaTematica
from revisiones.models import Aval, Revision
from usuarios.models import Rol

from .almacenamiento import subir_pdf_articulo
from .models import Articulo, VersionArticulo
from .test_detalle_articulo import crear_usuario

RUTA_FINAL = "articulos/1/final/f.pdf"
RUTA_COPYRIGHT = "articulos/1/copyright/c.pdf"
DIEZ_MB = 10 * 1024 * 1024


def pdf(nombre="final.pdf", tamano=20, mime="application/pdf"):
    """Archivo de prueba que empieza con la firma %PDF."""
    return SimpleUploadedFile(nombre, b"%PDF-" + b"x" * (tamano - 5), content_type=mime)


def dos_pdf(**cambios):
    """Los dos archivos de la entrega; "cambios" reemplaza o quita (None) alguno."""
    datos = {"pdf_final": pdf("publicacion.pdf"), "pdf_copyright": pdf("cesion.pdf", tamano=30)}
    datos.update(cambios)
    return {campo: archivo for campo, archivo in datos.items() if archivo is not None}


def subir_dos(*args, carpeta=""):
    """Simula Supabase: devuelve la ruta según la carpeta."""
    return RUTA_FINAL if carpeta == "final" else RUTA_COPYRIGHT

class VersionFinalTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.otro_autor = crear_usuario("otro@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurado = crear_usuario("jurado@ejemplo.com", Rol.Nombre.COMITE)

    def setUp(self):
        # Postulación, revisión y corrección cerradas; versión final abierta 5 días más.
        ahora = timezone.now()
        hoy = timezone.localdate()
        self.conferencia = Conferencia.objects.create(
            nombre="Nexo 2027",
            limite_postulacion=ahora - timedelta(days=30),
            limite_revision=ahora - timedelta(days=20),
            limite_correccion=ahora - timedelta(days=10),
            limite_version_final=ahora + timedelta(days=5),
            fecha_inicio_evento=hoy + timedelta(days=20),
            fecha_fin_evento=hoy + timedelta(days=22),
        )
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
            estado=Articulo.Estado.CON_AVAL_PRESENTACION,
        )
        self.url = reverse("articulos:version-final", args=[self.articulo.pk])

    # ------------------------------------------------------------- Ayudas
    def subir(self, usuario=None, datos=None):
        """POST como el usuario indicado (por defecto, el autor responsable)."""
        self.client.force_authenticate(user=usuario or self.autor)
        return self.client.post(self.url, dos_pdf() if datos is None else datos, format="multipart")

    def registrar_aval(self, tipo):
        """Un jurado ya registró su aval del tipo indicado (HU-31 o HU-33)."""
        revision, _ = Revision.objects.get_or_create(
            articulo=self.articulo, revisor=self.jurado,
            defaults={
                "estado": Revision.Estado.COMPLETADA, "decision": Revision.Decision.ACEPTADO,
                "comentarios": "Buen trabajo.", "fecha_entrega": timezone.now(),
            },
        )
        Aval.objects.create(
            revision=revision, tipo=tipo,
            decision=Aval.Decision.OTORGADO, comentarios="Documentos completos.",
        )

    def versiones(self):
        return VersionArticulo.objects.filter(articulo=self.articulo)

    # ------------------------------------------------ CP-29a: carga válida
    @patch("articulos.views.subir_pdf_articulo", side_effect=subir_dos)
    def test_el_autor_entrega_los_dos_pdf_en_una_version_final(self, subir):
        VersionArticulo.objects.create(
            articulo=self.articulo, tipo=VersionArticulo.Tipo.INICIAL, numero=1,
            ruta_pdf="articulos/1/v1.pdf", tamano_bytes=100,
        )

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        version = self.versiones().get(tipo=VersionArticulo.Tipo.FINAL)
        self.assertEqual(
            (version.numero, version.ruta_pdf, version.nombre_archivo, version.tamano_bytes),
            (2, RUTA_FINAL, "publicacion.pdf", 20),
        )
        self.assertEqual(
            (version.ruta_copyright, version.nombre_copyright, version.tamano_copyright_bytes),
            (RUTA_COPYRIGHT, "cesion.pdf", 30),
        )
        self.assertEqual(
            {campo: respuesta.data[campo] for campo in (
                "tipo", "numero", "nombre_archivo", "nombre_copyright", "tamano_copyright_bytes",
            )},
            {"tipo": "FINAL", "numero": 2, "nombre_archivo": "publicacion.pdf",
             "nombre_copyright": "cesion.pdf", "tamano_copyright_bytes": 30},
        )
        # El bucket es privado: ninguna de las dos rutas sale en la respuesta.
        self.assertNotIn("ruta_pdf", respuesta.data)
        self.assertNotIn("ruta_copyright", respuesta.data)
        # Cada archivo va a su carpeta (criterio 3).
        self.assertEqual(
            [llamada.kwargs["carpeta"] for llamada in subir.call_args_list], ["final", "copyright"]
        )

    @patch("articulos.views.subir_pdf_articulo", side_effect=subir_dos)
    def test_acepta_dos_pdf_de_exactamente_10_mb(self, subir):
        respuesta = self.subir(datos=dos_pdf(
            pdf_final=pdf(tamano=DIEZ_MB), pdf_copyright=pdf("c.pdf", tamano=DIEZ_MB),
        ))

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        version = self.versiones().get()
        self.assertEqual((version.tamano_bytes, version.tamano_copyright_bytes), (DIEZ_MB, DIEZ_MB))

    @patch("articulos.views.subir_pdf_articulo", side_effect=subir_dos)
    def test_antes_del_primer_aval_de_publicacion_puede_volver_a_entregar(self, subir):
        # Los avales de PRESENTACIÓN de la fase anterior no bloquean la entrega.
        self.registrar_aval(Aval.Tipo.PRESENTACION)

        self.assertEqual(self.subir().status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.subir().status_code, status.HTTP_201_CREATED)

        self.assertEqual(
            list(self.versiones().values_list("numero", "tipo")), [(1, "FINAL"), (2, "FINAL")]
        )

    # ------------------------------------------------------------- Permisos
    def test_sin_token_responde_401(self):
        respuesta = self.client.post(self.url, dos_pdf(), format="multipart")

        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_otro_rol_u_otro_autor_responden_403(self):
        for usuario in (self.comite, self.otro_autor):
            with self.subTest(usuario=usuario.correo):
                self.assertEqual(self.subir(usuario).status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.versiones().exists())

    def test_articulo_inexistente_responde_404(self):
        self.url = reverse("articulos:version-final", args=[999999])

        self.assertEqual(self.subir().status_code, status.HTTP_404_NOT_FOUND)

    # --------------------------------------------- CP-29b: estado y plazo
    @patch("articulos.views.subir_pdf_articulo")
    def test_solo_un_articulo_con_aval_de_presentacion_recibe_la_version_final(self, subir):
        for estado in (
            Articulo.Estado.APROBADO, Articulo.Estado.RECHAZADO,
            Articulo.Estado.CON_AVAL_PUBLICACION, Articulo.Estado.NO_SELECCIONADO,
        ):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.subir()

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(
                    respuesta.data["detail"],
                    f"El artículo está {Articulo.Estado(estado).label.upper()}: solo un "
                    f"artículo CON AVAL PARA PRESENTACIÓN puede recibir la versión final.",
                )
        subir.assert_not_called()  # no se gasta espacio en Supabase

    @patch("articulos.views.subir_pdf_articulo")
    def test_con_el_plazo_vencido_responde_400_con_la_fecha(self, subir):
        limite = timezone.now() - timedelta(seconds=1)
        Conferencia.objects.filter(pk=self.conferencia.pk).update(limite_version_final=limite)

        respuesta = self.subir()

        local = timezone.localtime(limite)
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            respuesta.data["detail"],
            f"El plazo de versión final de Nexo 2027 venció el {local:%d/%m/%Y} a las {local:%H:%M}.",
        )
        subir.assert_not_called()

    @patch("articulos.views.subir_pdf_articulo", side_effect=subir_dos)
    def test_el_instante_exacto_del_limite_todavia_se_acepta(self, subir):
        with patch("articulos.models.timezone.now", return_value=self.conferencia.limite_version_final):
            respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    # ------------------------------------------------- Avales (HU-33)
    @patch("articulos.views.subir_pdf_articulo")
    def test_con_un_aval_de_publicacion_ya_no_se_puede_reemplazar(self, subir):
        self.registrar_aval(Aval.Tipo.PUBLICACION)

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("aval de publicación", respuesta.data["detail"])
        subir.assert_not_called()

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.subir_pdf_articulo")
    def test_si_un_jurado_avala_mientras_sube_se_rechaza_y_se_borran_los_dos(self, subir, borrar):
        # Mientras los PDF suben, un jurado registra su aval de publicación:
        # la revisión que se repite dentro del bloqueo lo detecta.
        def subir_y_avalar(*args, carpeta=""):
            if carpeta == "copyright":
                self.registrar_aval(Aval.Tipo.PUBLICACION)
            return subir_dos(carpeta=carpeta)
        subir.side_effect = subir_y_avalar

        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            [llamada.args[0] for llamada in borrar.call_args_list], [RUTA_FINAL, RUTA_COPYRIGHT]
        )
        self.assertFalse(self.versiones().exists())

    # ------------------------------------------------------ Archivos (PDF)
    @patch("articulos.views.subir_pdf_articulo")
    def test_exige_los_dos_archivos_y_cada_uno_debe_ser_un_pdf_valido(self, subir):
        casos = {
            "sin archivos": ({}, "pdf_final"),
            "falta el final": (dos_pdf(pdf_final=None), "pdf_final"),
            "falta el copyright": (dos_pdf(pdf_copyright=None), "pdf_copyright"),
            "final .docx": (dos_pdf(pdf_final=pdf("final.docx")), "pdf_final"),
            "copyright sin firma %PDF": (
                dos_pdf(pdf_copyright=SimpleUploadedFile("c.pdf", b"texto", content_type="application/pdf")),
                "pdf_copyright",
            ),
            "copyright con otro MIME": (
                dos_pdf(pdf_copyright=pdf("c.pdf", mime="application/octet-stream")), "pdf_copyright",
            ),
            "final de más de 10 MB": (dos_pdf(pdf_final=pdf(tamano=DIEZ_MB + 1)), "pdf_final"),
            "copyright de más de 10 MB": (
                dos_pdf(pdf_copyright=pdf("c.pdf", tamano=DIEZ_MB + 1)), "pdf_copyright",
            ),
        }
        for caso, (datos, campo) in casos.items():
            with self.subTest(caso=caso):
                respuesta = self.subir(datos=datos)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(campo, respuesta.data)
        subir.assert_not_called()
        self.assertFalse(self.versiones().exists())

    def test_el_mensaje_dice_cual_archivo_falta(self):
        respuesta = self.subir(datos=dos_pdf(pdf_copyright=None))

        self.assertEqual(
            respuesta.data["pdf_copyright"],
            ["Debe adjuntar el formato de cesión de derechos (copyright)."],
        )

    # ------------------------------------------------------------- Supabase
    @patch("articulos.almacenamiento._bucket")
    def test_storage_guarda_cada_archivo_en_su_carpeta_con_nombre_aleatorio(self, obtener_bucket):
        obtener_bucket.return_value = MagicMock()

        final = subir_pdf_articulo(7, pdf("../../x.pdf"), carpeta="final")
        copyright_ = subir_pdf_articulo(7, pdf("../../x.pdf"), carpeta="copyright")
        inicial = subir_pdf_articulo(7, pdf())

        self.assertRegex(final, r"^articulos/7/final/[0-9a-f-]{36}\.pdf$")
        self.assertRegex(copyright_, r"^articulos/7/copyright/[0-9a-f-]{36}\.pdf$")
        self.assertRegex(inicial, r"^articulos/7/[0-9a-f-]{36}\.pdf$")  # HU-16 no cambia

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.subir_pdf_articulo", side_effect=[RUTA_FINAL, RuntimeError("caído")])
    def test_si_falla_el_copyright_se_borra_el_final_y_responde_503(self, subir, borrar):
        with self.assertLogs("articulos.views", level="ERROR"):
            respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        borrar.assert_called_once_with(RUTA_FINAL)
        self.assertFalse(self.versiones().exists())

    @patch("articulos.views.eliminar_pdf_articulo")
    @patch("articulos.views.registrar_version_final", side_effect=IntegrityError("duplicado"))
    @patch("articulos.views.subir_pdf_articulo", side_effect=subir_dos)
    def test_si_otra_carga_gana_el_numero_se_borran_los_dos_pdf(self, subir, registrar, borrar):
        respuesta = self.subir()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("al mismo tiempo", respuesta.data["detail"])
        self.assertEqual(
            [llamada.args[0] for llamada in borrar.call_args_list], [RUTA_FINAL, RUTA_COPYRIGHT]
        )

    # ------------------------------------------------- Base de datos
    def test_la_base_de_datos_solo_admite_copyright_completo_en_la_version_final(self):
        incoherentes = {
            "FINAL sin copyright": {"tipo": "FINAL"},
            "FINAL con ruta pero sin tamaño": {"tipo": "FINAL", "ruta_copyright": RUTA_COPYRIGHT},
            "CORRECCION con copyright": {
                "tipo": "CORRECCION", "ruta_copyright": RUTA_COPYRIGHT, "tamano_copyright_bytes": 30,
            },
            "copyright de más de 10 MB": {
                "tipo": "FINAL", "ruta_copyright": RUTA_COPYRIGHT, "tamano_copyright_bytes": DIEZ_MB + 1,
            },
        }
        for caso, campos in incoherentes.items():
            with self.subTest(caso=caso), self.assertRaises(IntegrityError), transaction.atomic():
                VersionArticulo.objects.create(
                    articulo=self.articulo, numero=1, ruta_pdf=RUTA_FINAL, **campos
                )