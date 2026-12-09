"""
Pruebas del aval de publicación (HU-33) y del NO_SELECCIONADO por avales de
publicación denegados (HU-34, criterio b).

Endpoint: GET y POST /api/articulos/{id}/aval-publicacion/

Cubren los casos de prueba de QA:
  - CP-30a (HU-33.3a): descarga de los dos PDF (final y copyright) con
    enlaces firmados, y cambio a CON_AVAL_PUBLICACION con el segundo aval.
  - CP-30b (HU-33.3b): un autor, otro miembro del Comité o el Administrador
    reciben 403.
Y además (HU-33.1c): la fila en el historial, 2 denegados a NO_SELECCIONADO,
aval único, estados que no admiten aval, versión FINAL obligatoria, que los
avales de presentación no cuentan, la consistencia con la HU-32 y dos
jurados que avalan al mismo tiempo (PostgreSQL).
"""

import threading
import time
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado, VersionArticulo
from usuarios.models import Rol

from . import aval as motor
from .models import Aval
from .test_aval_presentacion import crear_articulo_aprobado
from .test_asignacion_automatica import crear_conferencia, crear_usuario

OTORGADO, DENEGADO = Aval.Decision.OTORGADO, Aval.Decision.DENEGADO
URL_FINAL = "https://supabase.test/final.pdf?token=abc"
URL_COPYRIGHT = "https://supabase.test/copyright.pdf?token=abc"


def crear_articulo_con_aval_de_presentacion(conferencia, autor, jurados, con_final=True):
    """
    Artículo CON_AVAL_PRESENTACION: sus 3 jurados avalaron la presentación
    (HU-31) y, si se pide, el autor ya subió la versión final y el copyright (HU-32).
    """
    articulo = crear_articulo_aprobado(conferencia, autor, jurados)
    for revision in articulo.revisiones.all():
        Aval.objects.create(
            revision=revision, tipo=Aval.Tipo.PRESENTACION,
            decision=OTORGADO, comentarios="Lista para presentar.",
        )
    Articulo.objects.filter(pk=articulo.pk).update(estado=Articulo.Estado.CON_AVAL_PRESENTACION)
    if con_final:
        VersionArticulo.objects.create(
            articulo=articulo, tipo=VersionArticulo.Tipo.FINAL, numero=3,
            ruta_pdf=f"articulos/{articulo.id}/final/f.pdf",
            nombre_archivo="publicacion.pdf", tamano_bytes=2000,
            ruta_copyright=f"articulos/{articulo.id}/copyright/c.pdf",
            nombre_copyright="cesion.pdf", tamano_copyright_bytes=300,
        )
    articulo.refresh_from_db()
    return articulo


class AvalPublicacionTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurados = [crear_usuario(f"jurado{n}@ejemplo.com", Rol.Nombre.COMITE) for n in (1, 2, 3)]
        cls.otro_del_comite = crear_usuario("otro@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        cls.conferencia = crear_conferencia()

    def setUp(self):
        self.articulo = crear_articulo_con_aval_de_presentacion(
            self.conferencia, self.autor, self.jurados
        )
        self.url = reverse("articulos:aval-publicacion", args=[self.articulo.id])

    # ------------------------------------------------------------- Ayudas
    def avalar(self, usuario, decision=OTORGADO, comentarios="Documentos completos."):
        self.client.force_authenticate(user=usuario)
        return self.client.post(self.url, {"decision": decision, "comentarios": comentarios}, format="json")

    def consultar(self, usuario):
        self.client.force_authenticate(user=usuario)
        return self.client.get(self.url)

    def estado(self):
        self.articulo.refresh_from_db()
        return self.articulo.estado

    def historial(self):
        return HistorialEstado.objects.filter(articulo=self.articulo)

    def avales_de_publicacion(self):
        return Aval.objects.filter(revision__articulo=self.articulo, tipo=Aval.Tipo.PUBLICACION)

    # ------------------------------------- CP-30a: regla 2 de 3 (criterio 2)
    def test_cp30a_con_dos_avales_otorgados_pasa_a_con_aval_publicacion(self):
        primero = self.avalar(self.jurados[0])
        self.assertEqual(primero.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PRESENTACION)

        segundo = self.avalar(self.jurados[1])

        self.assertEqual(segundo.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PUBLICACION)
        self.assertEqual(segundo.data["articulo"]["estado"], "CON_AVAL_PUBLICACION")

    def test_el_cambio_queda_en_el_historial_con_quien_y_por_que(self):
        self.avalar(self.jurados[0])
        self.avalar(self.jurados[1])

        fila = self.historial().get()
        self.assertEqual(
            (fila.estado_anterior, fila.estado_nuevo, fila.usuario),
            ("CON_AVAL_PRESENTACION", "CON_AVAL_PUBLICACION", self.jurados[1]),
        )
        self.assertEqual(
            fila.observacion, "Aval de publicación por mayoría: 2 de 3 jurados lo otorgaron."
        )

    def test_los_avales_de_presentacion_no_cuentan_para_la_publicacion(self):
        # Los 3 jurados ya otorgaron el de presentación; el de publicación empieza en cero.
        respuesta = self.avalar(self.jurados[0])

        self.assertEqual(
            respuesta.data["conteo"],
            {"otorgados": 1, "denegados": 0, "registrados": 1, "jurados": 3, "mayoria_requerida": 2},
        )
        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PRESENTACION)

    def test_un_otorgado_y_un_denegado_esperan_al_tercer_jurado(self):
        self.avalar(self.jurados[0], OTORGADO)
        self.avalar(self.jurados[1], DENEGADO)
        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PRESENTACION)

        self.avalar(self.jurados[2], OTORGADO)

        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PUBLICACION)

    # --------------------------------- HU-34 (criterio b): 2 de 3 denegados
    def test_con_dos_avales_denegados_pasa_a_no_seleccionado(self):
        self.avalar(self.jurados[0], DENEGADO)
        self.avalar(self.jurados[1], DENEGADO)

        self.assertEqual(self.estado(), Articulo.Estado.NO_SELECCIONADO)
        fila = self.historial().get()
        self.assertEqual((fila.estado_anterior, fila.estado_nuevo), ("CON_AVAL_PRESENTACION", "NO_SELECCIONADO"))
        self.assertIn("negaron el aval de publicación", fila.observacion)

    def test_decidida_la_fase_el_tercer_jurado_ya_no_avala(self):
        self.avalar(self.jurados[0])
        self.avalar(self.jurados[1])

        respuesta = self.avalar(self.jurados[2], DENEGADO)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("solo se registra cuando está CON AVAL PARA PRESENTACIÓN", respuesta.data["detail"])
        self.assertEqual(self.historial().count(), 1)

    # -------------------------------------- CP-30b: solo los 3 jurados (403)
    def test_cp30b_autor_otro_del_comite_y_admin_reciben_403(self):
        for usuario in (self.autor, self.otro_del_comite, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.assertEqual(self.avalar(usuario).status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.consultar(usuario).status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.avales_de_publicacion().exists())

    def test_un_jurado_de_otro_articulo_recibe_403(self):
        otro = crear_articulo_con_aval_de_presentacion(self.conferencia, self.autor, [self.otro_del_comite])
        self.url = reverse("articulos:aval-publicacion", args=[otro.id])

        self.assertEqual(self.avalar(self.jurados[0]).status_code, status.HTTP_403_FORBIDDEN)

    def test_sin_token_401_y_articulo_inexistente_404(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, status.HTTP_401_UNAUTHORIZED)

        self.url = reverse("articulos:aval-publicacion", args=[99999])
        self.assertEqual(self.avalar(self.jurados[0]).status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------ Cuándo se puede avalar (criterio 1)
    def test_un_jurado_no_avala_dos_veces(self):
        self.avalar(self.jurados[0], OTORGADO)

        respuesta = self.avalar(self.jurados[0], DENEGADO)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Ya registró su aval de publicación", respuesta.data["detail"])

    def test_solo_un_articulo_con_aval_de_presentacion_recibe_aval_de_publicacion(self):
        for estado in (Articulo.Estado.APROBADO, Articulo.Estado.RECHAZADO, Articulo.Estado.NO_SELECCIONADO):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.avalar(self.jurados[0])

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("aval de publicación", respuesta.data["detail"])
        self.assertFalse(self.avales_de_publicacion().exists())

    def test_sin_version_final_y_copyright_no_hay_aval(self):
        sin_final = crear_articulo_con_aval_de_presentacion(
            self.conferencia, self.autor, self.jurados, con_final=False
        )
        self.url = reverse("articulos:aval-publicacion", args=[sin_final.id])

        respuesta = self.avalar(self.jurados[0])

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            respuesta.data["detail"],
            "El autor todavía no ha subido la versión final y el formato de copyright (HU-32).",
        )

    def test_decision_invalida_o_comentarios_vacios(self):
        for campo, (decision, comentarios) in {"decision": ("SI", "Bien."), "comentarios": (OTORGADO, " ")}.items():
            with self.subTest(campo=campo):
                respuesta = self.avalar(self.jurados[0], decision, comentarios)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(campo, respuesta.data)

    # -------------------------------------------- Consistencia con la HU-32
    @patch("articulos.views.subir_pdf_articulo")
    def test_con_el_primer_aval_el_autor_ya_no_reemplaza_la_version_final(self, subir):
        self.avalar(self.jurados[0])
        self.client.force_authenticate(user=self.autor)

        respuesta = self.client.post(
            reverse("articulos:version-final", args=[self.articulo.id]), {}, format="multipart"
        )

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("aval de publicación", respuesta.data["detail"])
        subir.assert_not_called()

    # --------------------------------- GET: descarga dual (criterio 3)
    @patch("revisiones.views.crear_urls_firmadas_pdf")
    def test_cp30a_el_jurado_descarga_el_pdf_final_y_el_copyright(self, firmar):
        firmar.return_value = {
            f"articulos/{self.articulo.id}/final/f.pdf": URL_FINAL,
            f"articulos/{self.articulo.id}/copyright/c.pdf": URL_COPYRIGHT,
        }

        respuesta = self.consultar(self.jurados[0])

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        documentos = respuesta.data["documentos"]
        self.assertEqual((documentos["version"], documentos["tipo"]), (3, "FINAL"))
        self.assertEqual(
            documentos["pdf"],
            {"nombre": "publicacion.pdf", "tamano_bytes": 2000, "url": URL_FINAL, "vence_en_segundos": 900},
        )
        self.assertEqual(
            documentos["copyright"],
            {"nombre": "cesion.pdf", "tamano_bytes": 300, "url": URL_COPYRIGHT, "vence_en_segundos": 900},
        )
        firmar.assert_called_once()  # los dos enlaces en UNA llamada
        self.assertNotIn("ruta", str(respuesta.data))  # nunca sale la ruta del bucket

    @patch("revisiones.views.crear_urls_firmadas_pdf", return_value={})
    def test_el_get_trae_el_aval_del_jurado_y_el_conteo(self, firmar):
        self.assertIsNone(self.consultar(self.jurados[0]).data["mi_aval"])
        self.avalar(self.jurados[0], comentarios="Copyright firmado.")

        datos = self.consultar(self.jurados[0]).data

        self.assertEqual(
            (datos["mi_aval"]["tipo"], datos["mi_aval"]["decision"], datos["mi_aval"]["comentarios"]),
            ("PUBLICACION", "OTORGADO", "Copyright firmado."),
        )
        self.assertEqual(datos["conteo"]["otorgados"], 1)
        self.assertEqual((datos["fase"], datos["articulo"]["estado"]), ("PUBLICACION", "CON_AVAL_PRESENTACION"))

    def test_sin_version_final_el_get_responde_documentos_null(self):
        sin_final = crear_articulo_con_aval_de_presentacion(
            self.conferencia, self.autor, self.jurados, con_final=False
        )
        self.url = reverse("articulos:aval-publicacion", args=[sin_final.id])

        self.assertIsNone(self.consultar(self.jurados[0]).data["documentos"])

    @patch("revisiones.views.crear_urls_firmadas_pdf", side_effect=RuntimeError("caído"))
    def test_si_supabase_falla_el_get_responde_sin_enlaces(self, firmar):
        with self.assertLogs("revisiones.views", level="ERROR"):
            respuesta = self.consultar(self.jurados[0])

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(
            (respuesta.data["documentos"]["pdf"]["url"], respuesta.data["documentos"]["copyright"]["url"]),
            (None, None),
        )

    @patch("revisiones.views.crear_urls_firmadas_pdf", return_value={})
    def test_el_get_de_presentacion_entrega_la_correccion_sin_copyright(self, firmar):
        respuesta = self.client.get(reverse("articulos:aval-presentacion", args=[self.articulo.id]))
        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.jurados[0])
        datos = self.client.get(reverse("articulos:aval-presentacion", args=[self.articulo.id])).data

        self.assertEqual((datos["fase"], datos["documentos"]["tipo"]), ("PRESENTACION", "CORRECCION"))
        self.assertIsNone(datos["documentos"]["copyright"])
        self.assertEqual(datos["mi_aval"]["decision"], "OTORGADO")


@skipUnless(connection.vendor == "postgresql", "El bloqueo de filas solo se prueba en PostgreSQL.")
class AvalesDePublicacionSimultaneosTests(TransactionTestCase):
    """
    Con un aval de publicación otorgado, los otros dos jurados otorgan al
    mismo tiempo: el estado cambia UNA sola vez y queda UNA fila en el historial.
    """

    serialized_rollback = True

    def test_el_estado_cambia_una_sola_vez(self):
        jurados = [crear_usuario(f"j{n}@ejemplo.com", Rol.Nombre.COMITE) for n in range(3)]
        articulo = crear_articulo_con_aval_de_presentacion(
            crear_conferencia(), crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR), jurados
        )
        datos = {"decision": OTORGADO, "comentarios": "Bien."}
        motor.registrar_aval(articulo.id, jurados[0], Aval.Tipo.PUBLICACION, datos)

        # Se demora el conteo para que las dos transacciones se crucen.
        original = motor.conteo_de_avales

        def conteo_lento(articulo, tipo):
            time.sleep(0.5)
            return original(articulo, tipo)

        resultados = []

        def avalar(jurado):
            try:
                motor.registrar_aval(articulo.id, jurado, Aval.Tipo.PUBLICACION, datos)
                resultados.append("ok")
            except Exception as error:  # noqa: BLE001 - se registra el tipo de error
                resultados.append(type(error).__name__)
            finally:
                connection.close()

        with patch.object(motor, "conteo_de_avales", conteo_lento):
            hilos = [threading.Thread(target=avalar, args=(jurado,)) for jurado in jurados[1:]]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join()

        self.assertEqual(sorted(resultados), ["AvalNoDisponible", "ok"])
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.CON_AVAL_PUBLICACION)
        self.assertEqual(HistorialEstado.objects.filter(articulo=articulo).count(), 1)