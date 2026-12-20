"""
Pruebas del dashboard del Comité Científico (HU-42.1b).

Endpoint: GET /api/dashboard/comite/

Cubren:
  - Tasas de aceptación y rechazo (CP-39b): coinciden con las decisiones de
    HISTORIAL_ESTADO, redondean bien los tercios y no dividen por cero.
  - Conteo de avales: los CON_AVAL_PUBLICACION también cuentan con aval
    para la agenda.
  - Las 5 líneas temáticas (CP-39a) y los 8 estados aparecen siempre, con 0
    si no tienen artículos.
  - Revisiones pendientes vs completadas y avance de las 3 evaluaciones por
    artículo, sin artículos deshabilitados ni sin jurados.
  - Filtro ?conferencia= (vigente, vacía e inexistente -> 400).
  - Permisos: 401 sin token; 403 a Admin, Autor y multirol con X-Rol-Activo AUTOR.
  - Rendimiento (criterio 2): número fijo de consultas y respuesta < 1.5 s.

Los artículos cambian de estado con Articulo.cambiar_estado, igual que en el
flujo real, para que cada paso quede en HISTORIAL_ESTADO.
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
from articulos.models import Articulo, HistorialEstado
from core.models import LineaTematica
from revisiones.models import Revision
from usuarios.models import Rol

E = Articulo.Estado

# Pasos desde POSTULADO hasta cada estado, como en el flujo real.
RUTAS = {
    E.POSTULADO: [],
    E.EN_REVISION: [E.EN_REVISION],
    E.APROBADO: [E.EN_REVISION, E.APROBADO],
    E.RECHAZADO: [E.EN_REVISION, E.RECHAZADO],
    E.CON_AVAL_PRESENTACION: [E.EN_REVISION, E.APROBADO, E.CON_AVAL_PRESENTACION],
    E.CON_AVAL_PUBLICACION: [
        E.EN_REVISION, E.APROBADO, E.CON_AVAL_PRESENTACION, E.CON_AVAL_PUBLICACION,
    ],
    E.NO_SELECCIONADO: [E.EN_REVISION, E.APROBADO, E.NO_SELECCIONADO],
}


def crear_en_estado(conferencia, linea, autor, titulo, estado):
    """Crea un artículo POSTULADO y lo lleva hasta "estado" dejando el historial."""
    articulo = crear_articulo(conferencia, linea, autor, titulo)
    Articulo.objects.filter(pk=articulo.pk).update(estado=E.POSTULADO)
    articulo.refresh_from_db()
    for paso in RUTAS[estado]:
        articulo.cambiar_estado(paso, usuario=None)
    return articulo


def asignar_revisiones(articulo, jurados, completadas):
    """Asigna los jurados: los primeros "completadas" ya entregaron su evaluación."""
    for numero, jurado in enumerate(jurados):
        if numero < completadas:
            Revision.objects.create(
                articulo=articulo,
                revisor=jurado,
                estado=Revision.Estado.COMPLETADA,
                decision=Revision.Decision.ACEPTADO,
                comentarios="Evaluación de prueba.",
                fecha_entrega=timezone.now(),
            )
        else:
            Revision.objects.create(articulo=articulo, revisor=jurado)


class DashboardComiteTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """
        Edición vigente con 9 artículos: uno por estado, más uno recién
        asignado (EN_REVISION, 0 de 3). Ocupan 4 de las 5 líneas; la 5.ª queda en 0.
        Edición pasada con 1 RECHAZADO y edición vacía sin artículos.
        """
        cls.comite = crear_usuario("comite.hu42@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu42@ejemplo.com", Rol.Nombre.ADMIN)
        cls.autor = crear_usuario("autor.hu42@ejemplo.com", Rol.Nombre.AUTOR)
        cls.multirol = crear_usuario("multi.hu42@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)
        cls.jurados = [
            crear_usuario(f"jurado{numero}.hu42@ejemplo.com", Rol.Nombre.COMITE)
            for numero in range(1, 4)
        ]

        cls.vigente = crear_conferencia(90)
        cls.pasada = crear_conferencia(-30, nombre="Nexo 2026")
        cls.vacia = crear_conferencia(-90, nombre="Nexo 2025")
        cls.lineas = list(LineaTematica.objects.order_by("nombre"))

        # (título, estado, línea, evaluaciones completadas o None si no tiene jurados)
        for titulo, estado, linea, completadas in (
            ("Postulado", E.POSTULADO, 0, None),
            ("No seleccionado", E.NO_SELECCIONADO, 0, 3),
            ("Recién asignado", E.EN_REVISION, 0, 0),
            ("En revisión", E.EN_REVISION, 1, 2),
            ("Aprobado", E.APROBADO, 2, 3),
            ("Rechazado", E.RECHAZADO, 2, 3),
            ("Aval presentación", E.CON_AVAL_PRESENTACION, 3, 3),
            ("Aval publicación", E.CON_AVAL_PUBLICACION, 3, 3),
        ):
            articulo = crear_en_estado(cls.vigente, cls.lineas[linea], cls.autor, titulo, estado)
            if completadas is not None:
                asignar_revisiones(articulo, cls.jurados, completadas)

        # Deshabilitado en revisión: su revisión pendiente ya no cuenta.
        retirado = crear_en_estado(cls.vigente, cls.lineas[1], cls.autor, "Retirado", E.EN_REVISION)
        asignar_revisiones(retirado, cls.jurados[:1], 0)
        retirado.deshabilitar(cls.comite, "Retirado por duplicado.")

        crear_en_estado(cls.pasada, cls.lineas[4], cls.autor, "Pasado rechazado", E.RECHAZADO)

    def setUp(self):
        self.url = reverse("dashboard:comite")
        self.client.force_authenticate(user=self.comite)

    def pedir_vigente(self):
        return self.client.get(self.url, {"conferencia": self.vigente.id})

    # ---------------------------------------------- Tasas (CP-39b) y avales
    def test_kpis_tasas_y_avales_de_la_edicion_vigente(self):
        respuesta = self.pedir_vigente()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["conferencia"], {"id": self.vigente.id, "nombre": "Nexo 2027"})
        # Aceptados por los jurados: no seleccionado, aprobado y los dos con aval.
        self.assertEqual(respuesta.data["tasas"], {
            "aceptados": 4,
            "rechazados": 1,
            "evaluados": 5,
            "tasa_aceptacion": 80.0,
            "tasa_rechazo": 20.0,
        })
        self.assertEqual(respuesta.data["avales"], {
            "pendientes_aval_presentacion": 1,
            "solo_aval_presentacion": 1,
            "con_aval_publicacion": 1,
            "con_aval_agenda": 2,
            "no_seleccionados": 1,
        })
        self.assertEqual(respuesta.data["kpis"], {
            "articulos_totales": 9,
            "en_revision": 2,
            "aceptados": 4,
            "rechazados": 1,
            "tasa_aceptacion": 80.0,
            "tasa_rechazo": 20.0,
            "con_aval_agenda": 2,
            "con_aval_publicacion": 1,
            "revisiones_pendientes": 4,
            "revisiones_completadas": 17,
        })

    def test_las_tasas_coinciden_con_historial_estado(self):
        """CP-39b: la misma cuenta que haría QA con SQL sobre historial_estado."""
        decisiones = HistorialEstado.objects.filter(articulo__conferencia=self.vigente)
        aceptados = decisiones.filter(estado_nuevo=E.APROBADO).values("articulo").distinct().count()
        rechazados = decisiones.filter(estado_nuevo=E.RECHAZADO).values("articulo").distinct().count()

        tasas = self.pedir_vigente().data["tasas"]

        self.assertEqual((tasas["aceptados"], tasas["rechazados"]), (aceptados, rechazados))

    def test_un_aceptado_sigue_contando_aunque_despues_cambie_de_estado(self):
        edicion = crear_conferencia(-120, nombre="Nexo Historial")
        retirado = crear_en_estado(edicion, self.lineas[0], self.autor, "Luego retirado", E.APROBADO)
        retirado.deshabilitar(self.comite, "Retirado.")
        sin_aval = crear_en_estado(edicion, self.lineas[0], self.autor, "Sin aval", E.NO_SELECCIONADO)
        # Una fila repetida (por ejemplo, cargada a mano) no lo cuenta dos veces.
        HistorialEstado.objects.create(
            articulo=sin_aval, estado_anterior=E.EN_REVISION, estado_nuevo=E.APROBADO
        )

        tasas = self.client.get(self.url, {"conferencia": edicion.id}).data["tasas"]

        self.assertEqual(
            (tasas["aceptados"], tasas["rechazados"], tasas["tasa_aceptacion"]), (2, 0, 100.0)
        )

    def test_sin_filtro_suma_todas_las_ediciones(self):
        respuesta = self.client.get(self.url)

        self.assertIsNone(respuesta.data["conferencia"])
        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], Articulo.objects.count())
        # 4 aceptados y 2 rechazados (1 vigente + 1 pasada).
        self.assertEqual(respuesta.data["tasas"]["evaluados"], 6)
        self.assertEqual(respuesta.data["tasas"]["tasa_aceptacion"], 66.67)
        self.assertEqual(respuesta.data["tasas"]["tasa_rechazo"], 33.33)

    def test_redondeo_de_tasas_en_tercios(self):
        edicion = crear_conferencia(-150, nombre="Nexo Tercios")
        for titulo, estado in (("A", E.APROBADO), ("B", E.RECHAZADO), ("C", E.RECHAZADO)):
            crear_en_estado(edicion, self.lineas[0], self.autor, titulo, estado)

        tasas = self.client.get(self.url, {"conferencia": edicion.id}).data["tasas"]

        self.assertEqual((tasas["tasa_aceptacion"], tasas["tasa_rechazo"]), (33.33, 66.67))

    def test_edicion_vacia_devuelve_ceros_sin_dividir_por_cero(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vacia.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], 0)
        self.assertEqual(respuesta.data["tasas"]["tasa_aceptacion"], 0.0)
        self.assertEqual(respuesta.data["tasas"]["tasa_rechazo"], 0.0)
        avance = respuesta.data["avance_evaluaciones"]
        self.assertEqual((avance["porcentaje_completadas"], avance["porcentaje_pendientes"]), (0.0, 0.0))
        self.assertTrue(all(fila["total"] == 0 for fila in avance["por_articulo"]))
        self.assertTrue(all(fila["total"] == 0 for fila in respuesta.data["articulos_por_linea"]))
    # ---------------------------------------------- Líneas (CP-39a) y estados
    def test_las_5_lineas_y_los_8_estados_aparecen_incluso_en_cero(self):
        respuesta = self.pedir_vigente()

        por_linea = respuesta.data["articulos_por_linea"]
        self.assertEqual(
            [fila["nombre"] for fila in por_linea], [linea.nombre for linea in self.lineas]
        )
        self.assertEqual([fila["total"] for fila in por_linea], [3, 2, 2, 2, 0])
        total_lineas = sum(fila["total"] for fila in por_linea)
        self.assertEqual(total_lineas, respuesta.data["kpis"]["articulos_totales"])

        por_estado = {fila["estado"]: fila["total"] for fila in respuesta.data["articulos_por_estado"]}
        self.assertEqual(list(por_estado), [estado.value for estado in E])
        self.assertEqual(por_estado[E.EN_REVISION], 2)
        self.assertEqual(por_estado[E.DESHABILITADO], 1)

    def test_las_lineas_coinciden_con_la_base_de_datos(self):
        """CP-39a: cada barra contra un conteo directo."""
        for fila in self.pedir_vigente().data["articulos_por_linea"]:
            with self.subTest(linea=fila["nombre"]):
                directo = Articulo.objects.filter(
                    conferencia=self.vigente, linea_tematica_id=fila["id"]
                ).count()
                self.assertEqual(fila["total"], directo)

    # ---------------------------------------------- Avance de evaluaciones
    def test_avance_de_evaluaciones_sin_deshabilitados_ni_postulados(self):
        avance = self.pedir_vigente().data["avance_evaluaciones"]

        self.assertEqual((avance["asignadas"], avance["completadas"], avance["pendientes"]), (21, 17, 4))
        self.assertEqual((avance["porcentaje_completadas"], avance["porcentaje_pendientes"]), (80.95, 19.05))
        # El POSTULADO no tiene jurados y el deshabilitado ya no se evalúa: no entran.
        self.assertEqual(
            [(fila["evaluaciones_completadas"], fila["total"]) for fila in avance["por_articulo"]],
            [(0, 1), (1, 0), (2, 1), (3, 5)],
        )
        self.assertEqual(avance["por_articulo"][3]["etiqueta"], "3 de 3 evaluaciones")

    # ---------------------------------------------- Filtro por conferencia
    def test_una_conferencia_que_no_existe_devuelve_400(self):
        for valor in ("abc", 99999):
            with self.subTest(valor=valor):
                respuesta = self.client.get(self.url, {"conferencia": valor})

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("conferencia", respuesta.data)

    # ---------------------------------------------- Permisos
    def test_solo_el_comite_puede_verlo(self):
        for usuario in (self.admin, self.autor):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.client.get(self.url).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.multirol)
        como_autor = self.client.get(self.url, HTTP_X_ROL_ACTIVO="AUTOR")
        como_comite = self.client.get(self.url, HTTP_X_ROL_ACTIVO="COMITE")
        self.assertEqual(como_autor.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(como_comite.status_code, status.HTTP_200_OK)

        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    # ---------------------------------------------- Rendimiento (criterio 2)
    def test_el_numero_de_consultas_no_crece_con_los_datos(self):
        with CaptureQueriesContext(connection) as pocos:
            self.client.get(self.url)
        for numero in range(20):
            articulo = crear_en_estado(
                self.vigente, self.lineas[numero % 5], self.autor, f"Masivo {numero}", E.APROBADO
            )
            asignar_revisiones(articulo, self.jurados, numero % 4)
        with CaptureQueriesContext(connection) as muchos:
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.data["kpis"]["articulos_totales"], Articulo.objects.count())
        self.assertEqual(len(muchos), len(pocos))

    def test_responde_en_menos_de_1_5_segundos(self):
        inicio = reloj.perf_counter()
        respuesta = self.client.get(self.url)
        duracion = reloj.perf_counter() - inicio

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertLess(duracion, 1.5)