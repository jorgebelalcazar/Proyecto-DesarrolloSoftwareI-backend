"""
Pruebas del aval de presentación (HU-31) y del NO_SELECCIONADO por avales
denegados (HU-34, criterio b).

Endpoint: POST /api/articulos/{id}/aval-presentacion/

Cubren los casos de prueba de QA:
  - CP-28a (HU-31.3a): con 2 de 3 avales otorgados, el artículo pasa a
    CON_AVAL_PRESENTACION de inmediato, con su fila en el historial.
  - CP-28b (HU-31.3b): un autor u otro miembro del Comité que no es jurado
    del artículo recibe 403.
  - CP-31a (HU-34.3a): con 2 de 3 avales denegados, pasa a NO_SELECCIONADO.
Y además: aval único por jurado, estados que no admiten aval, versión
corregida obligatoria, datos inválidos, formato de la respuesta, reglas de
la tabla AVAL y dos jurados que avalan al mismo tiempo (PostgreSQL).
"""

import threading
import time
from unittest import skipUnless
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado, VersionArticulo
from core.models import LineaTematica
from usuarios.models import Rol

from . import aval as motor
from .models import Aval, Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario

OTORGADO, DENEGADO = Aval.Decision.OTORGADO, Aval.Decision.DENEGADO


def crear_articulo_aprobado(conferencia, autor, jurados, con_correccion=True):
    """Artículo APROBADO por sus 3 jurados (HU-29) y, si se pide, con su versión corregida (HU-30)."""
    articulo = Articulo.objects.create(
        conferencia=conferencia,
        linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
        autor_responsable=autor, titulo="Optimización de redes neuronales",
        resumen="Resumen.", palabras_clave="redes", estado=Articulo.Estado.APROBADO,
    )
    for jurado in jurados:
        Revision.objects.create(
            articulo=articulo, revisor=jurado, estado=Revision.Estado.COMPLETADA,
            decision=Revision.Decision.ACEPTADO, comentarios="Bien.", fecha_entrega=timezone.now(),
        )
    if con_correccion:
        VersionArticulo.objects.create(
            articulo=articulo, tipo=VersionArticulo.Tipo.CORRECCION, numero=2,
            ruta_pdf=f"articulos/{articulo.id}/corregida.pdf",
        )
    return articulo


class AvalPresentacionTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurados = [crear_usuario(f"jurado{n}@ejemplo.com", Rol.Nombre.COMITE) for n in (1, 2, 3)]
        cls.otro_del_comite = crear_usuario("otro@ejemplo.com", Rol.Nombre.COMITE)
        cls.conferencia = crear_conferencia()

    def setUp(self):
        self.articulo = crear_articulo_aprobado(self.conferencia, self.autor, self.jurados)

    # ------------------------------------------------------------- Ayudas
    def avalar(self, usuario, decision=OTORGADO, comentarios="Atendió las observaciones.", articulo=None):
        self.client.force_authenticate(user=usuario)
        return self.client.post(
            reverse("articulos:aval-presentacion", args=[(articulo or self.articulo).id]),
            {"decision": decision, "comentarios": comentarios}, format="json",
        )

    def estado(self):
        self.articulo.refresh_from_db()
        return self.articulo.estado

    def historial(self):
        return HistorialEstado.objects.filter(articulo=self.articulo)

    # ---------------------------------------------- CP-28a: regla 2 de 3
    def test_cp28a_con_dos_avales_otorgados_pasa_a_con_aval_presentacion(self):
        self.avalar(self.jurados[0])
        self.assertEqual(self.estado(), Articulo.Estado.APROBADO)

        respuesta = self.avalar(self.jurados[1])

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PRESENTACION)
        fila = self.historial().get()
        self.assertEqual((fila.estado_anterior, fila.estado_nuevo), ("APROBADO", "CON_AVAL_PRESENTACION"))
        self.assertIn("2 de 3 jurados lo otorgaron", fila.observacion)

    def test_un_otorgado_y_un_denegado_esperan_al_tercer_jurado(self):
        self.avalar(self.jurados[0], OTORGADO)
        self.avalar(self.jurados[1], DENEGADO)
        self.assertEqual(self.estado(), Articulo.Estado.APROBADO)

        respuesta = self.avalar(self.jurados[2], OTORGADO)

        self.assertEqual(respuesta.data["conteo"]["otorgados"], 2)
        self.assertEqual(self.estado(), Articulo.Estado.CON_AVAL_PRESENTACION)

    # --------------------------------- CP-31a (HU-34): 2 de 3 denegados
    def test_cp31a_con_dos_avales_denegados_pasa_a_no_seleccionado(self):
        self.avalar(self.jurados[0], DENEGADO)
        self.avalar(self.jurados[1], DENEGADO)

        self.assertEqual(self.estado(), Articulo.Estado.NO_SELECCIONADO)
        fila = self.historial().get()
        self.assertEqual(fila.estado_nuevo, "NO_SELECCIONADO")
        self.assertIn("negaron el aval de presentación", fila.observacion)

    def test_decidida_la_fase_el_tercer_jurado_ya_no_avala(self):
        self.avalar(self.jurados[0])
        self.avalar(self.jurados[1])

        respuesta = self.avalar(self.jurados[2], DENEGADO)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.historial().count(), 1)

    # -------------------------------------------- CP-28b: solo los jurados
    def test_cp28b_otro_miembro_del_comite_recibe_403(self):
        respuesta = self.avalar(self.otro_del_comite)

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Aval.objects.exists())

    def test_cp28b_el_autor_recibe_403(self):
        respuesta = self.avalar(self.autor)

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_un_jurado_de_otro_articulo_recibe_403(self):
        otro = crear_articulo_aprobado(self.conferencia, self.autor, [self.otro_del_comite])

        respuesta = self.avalar(self.jurados[0], articulo=otro)

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_403_va_antes_que_los_datos_invalidos(self):
        respuesta = self.avalar(self.otro_del_comite, decision="INVENTADA", comentarios="")

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_sin_token_401_y_articulo_inexistente_404(self):
        self.client.force_authenticate(user=None)
        url = reverse("articulos:aval-presentacion", args=[self.articulo.id])
        self.assertEqual(self.client.post(url, {}, format="json").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.jurados[0])
        url = reverse("articulos:aval-presentacion", args=[99999])
        self.assertEqual(self.client.post(url, {}, format="json").status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------- Aval único (criterio 3)
    def test_un_jurado_no_avala_dos_veces(self):
        self.avalar(self.jurados[0], OTORGADO)

        respuesta = self.avalar(self.jurados[0], DENEGADO)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Ya registró su aval", respuesta.data["detail"])
        self.assertEqual(Aval.objects.get().decision, OTORGADO)

    # --------------------------------------- Cuándo se puede avalar
    def test_solo_un_articulo_aprobado_recibe_aval_de_presentacion(self):
        for estado in (Articulo.Estado.EN_REVISION, Articulo.Estado.RECHAZADO, Articulo.Estado.POSTULADO):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.avalar(self.jurados[0])

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("solo se registra cuando está APROBADO", respuesta.data["detail"])
        self.assertFalse(Aval.objects.exists())

    def test_un_articulo_deshabilitado_no_recibe_avales(self):
        self.articulo.deshabilitar(self.otro_del_comite, "No cumple la plantilla oficial del evento.")

        self.assertEqual(self.avalar(self.jurados[0]).status_code, status.HTTP_400_BAD_REQUEST)

    def test_sin_version_corregida_no_hay_aval(self):
        sin_pdf = crear_articulo_aprobado(self.conferencia, self.autor, self.jurados, con_correccion=False)

        respuesta = self.avalar(self.jurados[0], articulo=sin_pdf)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("versión corregida", respuesta.data["detail"])

    # -------------------------------------------------- Datos inválidos
    def test_decision_invalida_o_comentarios_vacios(self):
        casos = {"decision": ("ACEPTADO", "Bien."), "comentarios": (OTORGADO, "   ")}
        for campo, (decision, comentarios) in casos.items():
            with self.subTest(campo=campo):
                respuesta = self.avalar(self.jurados[0], decision, comentarios)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(campo, respuesta.data)
        self.assertFalse(Aval.objects.exists())

    # ---------------------------------------------- Formato de la respuesta
    def test_la_respuesta_trae_el_aval_el_estado_y_el_conteo(self):
        datos = self.avalar(self.jurados[0], comentarios="  Atendió todo.  ").data

        self.assertEqual(datos["aval"]["comentarios"], "Atendió todo.")
        self.assertTrue(str(datos["aval"]["fecha"]).endswith("-05:00"))
        self.assertEqual(datos["articulo"]["estado"], "APROBADO")
        self.assertEqual(
            datos["conteo"],
            {"otorgados": 1, "denegados": 0, "registrados": 1, "jurados": 3, "mayoria_requerida": 2},
        )


class TablaAvalTests(APITestCase):
    """Reglas que la base de datos garantiza por su cuenta."""

    @classmethod
    def setUpTestData(cls):
        jurado = crear_usuario("jurado@ejemplo.com", Rol.Nombre.COMITE)
        articulo = crear_articulo_aprobado(
            crear_conferencia(), crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR), [jurado]
        )
        cls.revision = articulo.revisiones.get()

    def test_un_aval_de_cada_tipo_por_revision(self):
        Aval.objects.create(revision=self.revision, tipo=Aval.Tipo.PRESENTACION, decision=OTORGADO, comentarios="Sí.")
        # El mismo jurado sí puede dar el aval de publicación (HU-33).
        Aval.objects.create(revision=self.revision, tipo=Aval.Tipo.PUBLICACION, decision=OTORGADO, comentarios="Sí.")

        with self.assertRaises(IntegrityError), transaction.atomic():
            Aval.objects.create(revision=self.revision, tipo=Aval.Tipo.PRESENTACION, decision=DENEGADO, comentarios="No.")

    def test_los_comentarios_no_pueden_quedar_vacios(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Aval.objects.create(revision=self.revision, tipo=Aval.Tipo.PRESENTACION, decision=OTORGADO, comentarios="")


@skipUnless(connection.vendor == "postgresql", "El bloqueo de filas solo se prueba en PostgreSQL.")
class AvalesSimultaneosTests(TransactionTestCase):
    """
    Con un aval otorgado, los otros dos jurados otorgan al mismo tiempo.

    Con el artículo bloqueado, el segundo espera al primero: el estado cambia
    UNA sola vez y el último recibe "la fase ya terminó". Sin el bloqueo, los
    dos contarían 2 y el historial quedaría con dos filas.
    """

    # TransactionTestCase vacía la base de datos al terminar, incluidos los
    # roles y las líneas temáticas que cargan las migraciones. Con esto se
    # restauran al empezar, sin importar qué prueba corrió antes.
    serialized_rollback = True

    def test_el_estado_cambia_una_sola_vez(self):
        jurados = [crear_usuario(f"j{n}@ejemplo.com", Rol.Nombre.COMITE) for n in range(3)]
        articulo = crear_articulo_aprobado(
            crear_conferencia(), crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR), jurados
        )
        datos = {"decision": OTORGADO, "comentarios": "Bien."}
        motor.registrar_aval(articulo.id, jurados[0], Aval.Tipo.PRESENTACION, datos)

        # Se demora el conteo para que las dos transacciones se crucen.
        original = motor.conteo_de_avales

        def conteo_lento(articulo, tipo):
            time.sleep(0.5)
            return original(articulo, tipo)

        resultados = []

        def avalar(jurado):
            try:
                motor.registrar_aval(articulo.id, jurado, Aval.Tipo.PRESENTACION, datos)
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
        self.assertEqual(articulo.estado, Articulo.Estado.CON_AVAL_PRESENTACION)
        self.assertEqual(HistorialEstado.objects.filter(articulo=articulo).count(), 1)