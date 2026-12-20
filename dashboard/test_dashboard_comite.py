"""
Pruebas del dashboard del Comité Científico (HU-42.1b).

Endpoint: GET /api/dashboard/comite/

Cubren:
- Exactitud matemática de tasas de aceptación/rechazo (incluyendo redondeo
  de tercios y ausencia de división por cero cuando no hay artículos evaluados).
- Conteo exacto de avales: los artículos con CON_AVAL_PUBLICACION conservan
  su conteo dentro de con_aval_agenda.
- Las 5 líneas temáticas y los 8 estados aparecen siempre, incluso en 0.
- Progreso de revisiones pendientes vs completadas y avance de las 3
  evaluaciones por artículo (excluyendo artículos DESHABILITADO).
- Filtro ?conferencia= (edición vigente, vacía e inexistente -> 400).
- Permisos: 401 sin token, 403 a ADMIN, AUTOR y multi-rol con X-Rol-Activo: AUTOR.
- Rendimiento: número fijo de consultas y respuesta < 1.5 s.
"""

import time as reloj

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from agenda.test_editar_agenda import crear_articulo
from agenda.test_salas import crear_conferencia, crear_usuario
from articulos.models import Articulo
from core.models import LineaTematica
from revisiones.models import Revision
from revisiones.reglas import JURADOS_POR_ARTICULO
from usuarios.models import Rol


def crear_revision(articulo, revisor, estado=Revision.Estado.PENDIENTE, decision=""):
    """Crea una revisión cumpliendo ck_revision_estado_coherente."""
    if estado == Revision.Estado.COMPLETADA:
        return Revision.objects.create(
            articulo=articulo,
            revisor=revisor,
            estado=estado,
            decision=decision or Revision.Decision.ACEPTADO,
            comentarios="Evaluación de prueba.",
            fecha_entrega=timezone.now(),
        )
    return Revision.objects.create(articulo=articulo, revisor=revisor, estado=estado)


def asignar_3_completadas(articulo, jurados, decision=Revision.Decision.ACEPTADO):
    """Registra la terna completa de revisiones completadas para un artículo."""
    for jurado in jurados:
        crear_revision(articulo, jurado, Revision.Estado.COMPLETADA, decision)


class DashboardComiteTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """
        Edición vigente con 8 artículos (uno por cada estado de Articulo.Estado)
        distribuidos en 4 de las 5 líneas temáticas, dejando la 5.ª en 0.
        Edición pasada con 1 artículo RECHAZADO y edición vacía con 0 artículos.
        """
        cls.comite = crear_usuario("comite.hu42@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu42@ejemplo.com", Rol.Nombre.ADMIN)
        cls.autor = crear_usuario("autor.hu42@ejemplo.com", Rol.Nombre.AUTOR)
        cls.multirol = crear_usuario(
            "multi.hu42@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR
        )
        cls.jurados = [
            crear_usuario(f"jurado{i}.hu42@ejemplo.com", Rol.Nombre.COMITE)
            for i in range(1, JURADOS_POR_ARTICULO + 1)
        ]

        cls.vigente = crear_conferencia(90)
        cls.pasada = crear_conferencia(-30, nombre="Nexo 2026")
        cls.vacia = crear_conferencia(-90, nombre="Nexo 2025")
        cls.lineas = list(LineaTematica.objects.order_by("nombre"))

        def nuevo(conferencia, linea, titulo, estado):
            art = crear_articulo(conferencia, linea, cls.autor, titulo)
            Articulo.objects.filter(pk=art.pk).update(estado=estado)
            art.refresh_from_db()
            return art

        nuevo(cls.vigente, cls.lineas[0], "Postulado", Articulo.Estado.POSTULADO)
        art_no_sel = nuevo(
            cls.vigente, cls.lineas[0], "No sel", Articulo.Estado.NO_SELECCIONADO
        )
        asignar_3_completadas(art_no_sel, cls.jurados)

        art_rev = nuevo(
            cls.vigente, cls.lineas[1], "En revision", Articulo.Estado.EN_REVISION
        )
        crear_revision(art_rev, cls.jurados[0], Revision.Estado.COMPLETADA)
        crear_revision(art_rev, cls.jurados[1], Revision.Estado.COMPLETADA)
        crear_revision(art_rev, cls.jurados[2], Revision.Estado.PENDIENTE)

        art_deshab = crear_articulo(
            cls.vigente, cls.lineas[1], cls.autor, "Deshabilitado"
        )
        crear_revision(art_deshab, cls.jurados[0], Revision.Estado.PENDIENTE)
        art_deshab.deshabilitar(cls.comite, "Retirado por duplicado.")

        art_aprob = nuevo(
            cls.vigente, cls.lineas[2], "Aprobado", Articulo.Estado.APROBADO
        )
        asignar_3_completadas(art_aprob, cls.jurados, Revision.Decision.ACEPTADO)
        art_rech = nuevo(
            cls.vigente, cls.lineas[2], "Rechazado", Articulo.Estado.RECHAZADO
        )
        asignar_3_completadas(art_rech, cls.jurados, Revision.Decision.RECHAZADO)

        art_pres = nuevo(
            cls.vigente,
            cls.lineas[3],
            "Aval pres",
            Articulo.Estado.CON_AVAL_PRESENTACION,
        )
        asignar_3_completadas(art_pres, cls.jurados)
        art_pub = nuevo(
            cls.vigente,
            cls.lineas[3],
            "Aval pub",
            Articulo.Estado.CON_AVAL_PUBLICACION,
        )
        asignar_3_completadas(art_pub, cls.jurados)

        nuevo(cls.pasada, cls.lineas[4], "Pasado rechazado", Articulo.Estado.RECHAZADO)

    def setUp(self):
        self.url = reverse("dashboard:comite")
        self.client.force_authenticate(user=self.comite)


    def test_tasas_y_avales_de_la_edicion_vigente(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vigente.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(
            respuesta.data["conferencia"],
            {"id": self.vigente.id, "nombre": self.vigente.nombre},
        )

        self.assertEqual(
            respuesta.data["tasas"],
            {
                "aceptados": 3,
                "rechazados": 1,
                "no_seleccionados": 1,
                "evaluados": 4,
                "tasa_aceptacion": 75.0,
                "tasa_rechazo": 25.0,
            },
        )
 
        self.assertEqual(
            respuesta.data["avales"],
            {
                "pendientes_aval_presentacion": 1,
                "solo_aval_presentacion": 1,
                "con_aval_publicacion": 1,
                "con_aval_agenda": 2,
                "no_seleccionados": 1,
            },
        )
        self.assertEqual(
            respuesta.data["kpis"],
            {
                "articulos_totales": 8,
                "en_revision": 1,
                "aceptados": 3,
                "rechazados": 1,
                "tasa_aceptacion": 75.0,
                "tasa_rechazo": 25.0,
                "con_aval_agenda": 2,
                "con_aval_publicacion": 1,
                "revisiones_pendientes": 1,
                "revisiones_completadas": 17,
            },
        )

    def test_sin_filtro_agrega_todas_las_ediciones(self):
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["conferencia"])
        # 3 aceptados (vigente) y 2 rechazados (vigente + pasada) -> 60% / 40%.
        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], 9)
        self.assertEqual(respuesta.data["tasas"]["evaluados"], 5)
        self.assertEqual(respuesta.data["tasas"]["tasa_aceptacion"], 60.0)
        self.assertEqual(respuesta.data["tasas"]["tasa_rechazo"], 40.0)

    def test_redondeo_de_tasas_en_tercios(self):
        edicion = crear_conferencia(-150, nombre="Nexo Tercios")
        for titulo, estado in (
            ("A1", Articulo.Estado.APROBADO),
            ("A2", Articulo.Estado.CON_AVAL_PUBLICACION),
            ("R1", Articulo.Estado.RECHAZADO),
        ):
            art = crear_articulo(edicion, self.lineas[0], self.autor, titulo)
            Articulo.objects.filter(pk=art.pk).update(estado=estado)

        tasas = self.client.get(self.url, {"conferencia": edicion.id}).data["tasas"]

        self.assertEqual(tasas["tasa_aceptacion"], 66.67)
        self.assertEqual(tasas["tasa_rechazo"], 33.33)
        self.assertEqual(tasas["tasa_aceptacion"] + tasas["tasa_rechazo"], 100.0)

    def test_edicion_vacia_devuelve_ceros_sin_error(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vacia.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], 0)
        self.assertEqual(respuesta.data["tasas"]["tasa_aceptacion"], 0.0)
        self.assertEqual(respuesta.data["tasas"]["tasa_rechazo"], 0.0)
        self.assertEqual(respuesta.data["avales"]["con_aval_agenda"], 0)
        self.assertEqual(
            respuesta.data["avance_evaluaciones"]["porcentaje_completadas"], 0.0
        )
        self.assertEqual(
            respuesta.data["avance_evaluaciones"]["porcentaje_pendientes"], 0.0
        )
        self.assertEqual(len(respuesta.data["articulos_por_linea"]), 5)
        self.assertTrue(
            all(f["total"] == 0 for f in respuesta.data["articulos_por_linea"])
        )

    def test_lineas_tematicas_y_estados_aparecen_completos_incluso_en_cero(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vigente.id})

        por_linea = respuesta.data["articulos_por_linea"]
        self.assertEqual(len(por_linea), 5)
        self.assertEqual(
            [fila["nombre"] for fila in por_linea],
            [linea.nombre for linea in self.lineas],
        )
        self.assertEqual([fila["total"] for fila in por_linea], [2, 2, 2, 2, 0])

        por_estado = respuesta.data["articulos_por_estado"]
        self.assertEqual(
            [fila["estado"] for fila in por_estado],
            [estado.value for estado in Articulo.Estado],
        )
        self.assertTrue(all(fila["total"] == 1 for fila in por_estado))

    def test_avance_de_evaluaciones_excluye_deshabilitados(self):
        avance = self.client.get(self.url, {"conferencia": self.vigente.id}).data[
            "avance_evaluaciones"
        ]

        self.assertEqual(avance["asignadas"], 18)
        self.assertEqual(avance["completadas"], 17)
        self.assertEqual(avance["pendientes"], 1)
        self.assertEqual(avance["porcentaje_completadas"], 94.44)
        self.assertEqual(avance["porcentaje_pendientes"], 5.56)
        self.assertEqual(
            [(f["evaluaciones_completadas"], f["total"]) for f in avance["por_articulo"]],
            [(0, 1), (1, 0), (2, 1), (3, 5)],
        )

    def test_conferencia_inexistente_devuelve_400(self):
        for valor in ("abc", 99999):
            with self.subTest(valor=valor):
                respuesta = self.client.get(self.url, {"conferencia": valor})
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("conferencia", respuesta.data)

    def test_solo_comite_activo_puede_acceder(self):
        for usuario in (self.admin, self.autor):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(
                    self.client.get(self.url).status_code, status.HTTP_403_FORBIDDEN
                )

        self.client.force_authenticate(user=self.multirol)
        self.assertEqual(
            self.client.get(self.url, HTTP_X_ROL_ACTIVO="AUTOR").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get(self.url, HTTP_X_ROL_ACTIVO="COMITE").status_code,
            status.HTTP_200_OK,
        )

        self.client.force_authenticate(user=None)
        self.assertEqual(
            self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED
        )

    def test_numero_de_consultas_fijo_y_respuesta_rapida(self):
        with CaptureQueriesContext(connection) as pocos:
            self.client.get(self.url)

        for numero in range(20):
            autor = crear_usuario(f"masivo{numero}.hu42@ejemplo.com", Rol.Nombre.AUTOR)
            art = crear_articulo(
                self.vigente, self.lineas[numero % 5], autor, f"Masivo {numero}"
            )
            crear_revision(art, self.jurados[0], Revision.Estado.COMPLETADA)

        inicio = reloj.perf_counter()
        with CaptureQueriesContext(connection) as muchos:
            respuesta = self.client.get(self.url)
        duracion = reloj.perf_counter() - inicio

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(
            respuesta.data["kpis"]["articulos_totales"], Articulo.objects.count()
        )
        self.assertEqual(len(muchos), len(pocos))
        self.assertLess(duracion, 1.5)