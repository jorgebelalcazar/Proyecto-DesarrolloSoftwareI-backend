"""
Pruebas del dashboard del Autor (HU-43.1b).

Endpoint: GET /api/dashboard/autor/

Cubren:
  - CP-40a: aislamiento estricto entre cuentas de Autor. Solo cuentan los
    artículos con autor_responsable = usuario del token; firmar como
    coautor no los suma.
  - CP-40b: próxima fecha límite con días y horas exactos, en hora de Colombia.
  - Avales recibidos y los 8 estados, aunque estén en 0.
  - Filtro ?conferencia= y caso sin edición vigente.
  - Permisos: 401 sin token; 403 a Comité, Admin y multirol con X-Rol-Activo COMITE.
  - Rendimiento: número fijo de consultas y respuesta < 1.5 s.
"""

import time as reloj
from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from agenda.test_editar_agenda import crear_articulo
from agenda.test_salas import crear_conferencia, crear_usuario
from articulos.models import Articulo
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .metricas import proxima_fecha_limite

E = Articulo.Estado


def crear_en_estado(conferencia, linea, autor, titulo, estado, coautores=()):
    """Artículo del autor indicado en el estado pedido."""
    articulo = crear_articulo(conferencia, linea, autor, titulo, coautores)
    Articulo.objects.filter(pk=articulo.pk).update(estado=estado)
    return articulo


class DashboardAutorTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """
        Edición vigente con la corrección abierta (vence en 3 días y 2 horas)
        y edición pasada con todos los plazos vencidos.

        Autor A: 3 artículos en la vigente y 1 en la pasada.
        Autor B: 4 en la vigente; en uno de ellos A firma como coautor.
        """
        cls.autor_a = crear_usuario("autor.a.hu43@ejemplo.com", Rol.Nombre.AUTOR)
        cls.autor_b = crear_usuario("autor.b.hu43@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite.hu43@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu43@ejemplo.com", Rol.Nombre.ADMIN)
        cls.multirol = crear_usuario("multi.hu43@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)

        # Plazos en orden, como exige el CHECK de la tabla conferencia.
        ahora = timezone.now()
        cls.vigente = crear_conferencia(90)
        cls.vigente.limite_postulacion = ahora - timedelta(days=5)
        cls.vigente.limite_revision = ahora - timedelta(days=1)
        cls.vigente.limite_correccion = ahora + timedelta(days=3, hours=2, minutes=30)
        cls.vigente.limite_version_final = ahora + timedelta(days=15)
        cls.vigente.save(update_fields=[
            "limite_postulacion", "limite_revision", "limite_correccion", "limite_version_final",
        ])
        cls.pasada = crear_conferencia(-30, nombre="Nexo 2026")
        linea = LineaTematica.objects.order_by("id").first()

        for titulo, estado in (("A1", E.POSTULADO), ("A2", E.CON_AVAL_PRESENTACION), ("A3", E.APROBADO)):
            crear_en_estado(cls.vigente, linea, cls.autor_a, titulo, estado)
        crear_en_estado(cls.pasada, linea, cls.autor_a, "A4", E.CON_AVAL_PUBLICACION)

        for titulo, estado in (("B1", E.APROBADO), ("B2", E.CON_AVAL_PUBLICACION), ("B3", E.RECHAZADO)):
            crear_en_estado(cls.vigente, linea, cls.autor_b, titulo, estado)
        crear_en_estado(
            cls.vigente, linea, cls.autor_b, "B4 con A de coautor", E.EN_REVISION,
            coautores=[cls.autor_a.correo],
        )

    def setUp(self):
        self.url = reverse("dashboard:autor")
        self.client.force_authenticate(user=self.autor_a)

    def por_estado(self, respuesta):
        return {fila["estado"]: fila["total"] for fila in respuesta.data["articulos_por_estado"]}

    # ---------------------------------------------- CP-40a: aislamiento
    def test_el_autor_solo_ve_sus_articulos(self):
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["conferencia"])
        propios = Articulo.objects.filter(autor_responsable=self.autor_a)
        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], propios.count())
        for estado, total in self.por_estado(respuesta).items():
            with self.subTest(estado=estado):
                self.assertEqual(total, propios.filter(estado=estado).count())

    def test_dos_autores_no_se_mezclan(self):
        respuesta_a = self.client.get(self.url)
        self.client.force_authenticate(user=self.autor_b)
        respuesta_b = self.client.get(self.url)
        de_a, de_b = self.por_estado(respuesta_a), self.por_estado(respuesta_b)

        self.assertEqual(sum(de_a.values()), 4)
        self.assertEqual(sum(de_b.values()), 4)
        # B tiene un RECHAZADO y A no: no se filtra a A.
        self.assertEqual((de_a[E.RECHAZADO], de_b[E.RECHAZADO]), (0, 1))
        # En evaluación: el POSTULADO de A; el EN_REVISION de B.
        self.assertEqual(respuesta_a.data["kpis"]["en_evaluacion"], 1)
        self.assertEqual(respuesta_b.data["kpis"]["en_evaluacion"], 1)

    def test_firmar_como_coautor_no_suma_el_articulo(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vigente.id})

        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], 3)
        self.assertEqual(self.por_estado(respuesta)[E.EN_REVISION], 0)

    # ---------------------------------------------- Avales y estados
    def test_kpis_avales_y_los_8_estados_de_la_edicion_vigente(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vigente.id})

        self.assertEqual(respuesta.data["conferencia"], {"id": self.vigente.id, "nombre": "Nexo 2027"})
        self.assertEqual(respuesta.data["kpis"], {
            "articulos_totales": 3,
            "en_evaluacion": 1,
            "con_aval_presentacion": 1,
            "con_aval_publicacion": 0,
        })
        self.assertEqual(respuesta.data["avales"], {
            "esperando_aval": 1,
            "con_aval_presentacion": 1,
            "con_aval_publicacion": 0,
            "no_seleccionados": 0,
        })
        self.assertEqual(list(self.por_estado(respuesta)), [estado.value for estado in E])

    def test_el_aval_de_publicacion_tambien_cuenta_el_de_presentacion(self):
        avales = self.client.get(self.url, {"conferencia": self.pasada.id}).data["avales"]

        self.assertEqual((avales["con_aval_presentacion"], avales["con_aval_publicacion"]), (1, 1))
    # ---------------------------------------------- CP-40b: próxima fecha límite
    def test_proxima_fecha_limite_con_dias_y_horas_en_hora_colombia(self):
        proxima = self.client.get(self.url).data["proxima_fecha_limite"]

        self.assertEqual(proxima["tipo"], "CORRECCION")
        self.assertEqual((proxima["dias_restantes"], proxima["horas_restantes"]), (3, 2))
        self.assertTrue(proxima["fecha_limite"].endswith("-05:00"))
        self.assertEqual(
            proxima["fecha_limite"], timezone.localtime(self.vigente.limite_correccion).isoformat()
        )
        # Sin filtro, el plazo es de la edición vigente.
        self.assertEqual(proxima["conferencia"], {"id": self.vigente.id, "nombre": "Nexo 2027"})

    def test_el_plazo_pasa_al_siguiente_cuando_vence(self):
        correccion = self.vigente.limite_correccion

        en_la_hora_exacta = proxima_fecha_limite(self.vigente, ahora=correccion)
        un_segundo_despues = proxima_fecha_limite(self.vigente, ahora=correccion + timedelta(seconds=1))
        todo_vencido = proxima_fecha_limite(
            self.vigente, ahora=self.vigente.limite_version_final + timedelta(seconds=1)
        )

        self.assertEqual(en_la_hora_exacta["tipo"], "CORRECCION")
        self.assertEqual(en_la_hora_exacta["dias_restantes"], 0)
        self.assertEqual(un_segundo_despues["tipo"], "VERSION_FINAL")
        self.assertIsNone(todo_vencido)

    def test_una_edicion_con_plazos_vencidos_no_tiene_proxima_fecha(self):
        respuesta = self.client.get(self.url, {"conferencia": self.pasada.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["proxima_fecha_limite"])

    def test_sin_edicion_vigente_responde_200_sin_plazo(self):
        with patch.object(Conferencia.objects, "vigente", return_value=None):
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["proxima_fecha_limite"])
        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], 4)

    def test_una_conferencia_que_no_existe_devuelve_400(self):
        for valor in ("abc", 99999):
            with self.subTest(valor=valor):
                respuesta = self.client.get(self.url, {"conferencia": valor})

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("conferencia", respuesta.data)

    # ---------------------------------------------- Permisos
    def test_solo_el_rol_autor_puede_verlo(self):
        for usuario in (self.comite, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.client.get(self.url).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.multirol)
        como_comite = self.client.get(self.url, HTTP_X_ROL_ACTIVO="COMITE")
        como_autor = self.client.get(self.url, HTTP_X_ROL_ACTIVO="AUTOR")
        self.assertEqual(como_comite.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(como_autor.status_code, status.HTTP_200_OK)
        self.assertEqual(como_autor.data["kpis"]["articulos_totales"], 0)

        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    # ---------------------------------------------- Rendimiento
    def test_el_numero_de_consultas_no_crece_con_los_datos(self):
        with CaptureQueriesContext(connection) as pocos:
            self.client.get(self.url)
        linea = LineaTematica.objects.order_by("id").first()
        for numero in range(20):
            crear_en_estado(self.vigente, linea, self.autor_a, f"Masivo {numero}", E.POSTULADO)
        with CaptureQueriesContext(connection) as muchos:
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], 24)
        self.assertEqual(len(muchos), len(pocos))

    def test_responde_en_menos_de_1_5_segundos(self):
        inicio = reloj.perf_counter()
        respuesta = self.client.get(self.url)
        duracion = reloj.perf_counter() - inicio

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertLess(duracion, 1.5)