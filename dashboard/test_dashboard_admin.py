"""
Pruebas del dashboard del Administrador (HU-41.1b).

Endpoint: GET /api/dashboard/admin/

Cubren:
  - CP-38a (HU-41.3a): las cifras de las tarjetas KPI y de las gráficas
    coinciden con consultas directas a la base de datos.
  - CP-38b (HU-41.3b): un Autor (y un miembro del Comité) recibe 403.
  - Categorías completas: los 3 roles y todos los estados aparecen, con 0 si
    no tienen datos, para que ApexCharts dibuje siempre todas las barras.
  - Filtro ?conferencia= (HU-44.1a) y actividad de los últimos 6 meses.
  - Rendimiento (criterio 2): número fijo de consultas y respuesta < 1.5 s.
"""

import time as reloj
from datetime import datetime, time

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
from usuarios.models import Rol, Usuario, UsuarioRol

from .metricas import MESES_ACTIVIDAD, meses_recientes


def a_mitad_de_mes(primer_dia):
    """Fecha con hora (hora de Colombia) a mitad del mes indicado."""
    return timezone.make_aware(datetime.combine(primer_dia.replace(day=15), time(12, 0)))


class DashboardAdminTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """
        Usuarios de los 3 roles (uno desactivado y uno con dos roles), dos
        ediciones y 4 artículos: 3 en la vigente y 1 en la pasada.
        """
        cls.admin = crear_usuario("admin.hu41@ejemplo.com", Rol.Nombre.ADMIN)
        cls.comite = crear_usuario("comite.hu41@ejemplo.com", Rol.Nombre.COMITE)
        cls.autor = crear_usuario("autor.hu41@ejemplo.com", Rol.Nombre.AUTOR)
        cls.inactivo = crear_usuario("inactivo.hu41@ejemplo.com", Rol.Nombre.AUTOR)
        Usuario.objects.filter(pk=cls.inactivo.pk).update(activo=False)
        cls.multirol = crear_usuario("multi.hu41@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)

        cls.vigente = crear_conferencia(90)
        cls.pasada = crear_conferencia(-30, nombre="Nexo 2026")
        linea = LineaTematica.objects.order_by("id").first()
        for titulo, estado, conferencia in (
            ("Uno", "POSTULADO", cls.vigente),
            ("Dos", "POSTULADO", cls.vigente),
            ("Tres", "CON_AVAL_PRESENTACION", cls.vigente),
            ("Cuatro", "RECHAZADO", cls.pasada),
        ):
            articulo = crear_articulo(conferencia, linea, cls.autor, titulo)
            Articulo.objects.filter(pk=articulo.pk).update(estado=estado)

    def setUp(self):
        self.url = reverse("dashboard:admin")
        self.client.force_authenticate(user=self.admin)

    # ---------------------------------------------- CP-38a: cifras exactas
    def test_las_tarjetas_kpi_coinciden_con_la_base_de_datos(self):
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["conferencia"])
        self.assertEqual(respuesta.data["kpis"], {
            "usuarios_totales": Usuario.objects.count(),
            "usuarios_activos": Usuario.objects.filter(activo=True).count(),
            "usuarios_inactivos": Usuario.objects.filter(activo=False).count(),
            "conferencias": Conferencia.objects.count(),
            "articulos": Articulo.objects.count(),
        })
        self.assertGreaterEqual(respuesta.data["kpis"]["usuarios_inactivos"], 1)

    def test_usuarios_por_rol_trae_los_3_roles_con_totales_exactos(self):
        respuesta = self.client.get(self.url)

        por_rol = respuesta.data["usuarios_por_rol"]
        self.assertEqual([fila["rol"] for fila in por_rol], ["ADMIN", "COMITE", "AUTOR"])
        for fila in por_rol:
            with self.subTest(rol=fila["rol"]):
                del_rol = UsuarioRol.objects.filter(rol__nombre=fila["rol"])
                self.assertEqual(fila["total"], del_rol.count())
                self.assertEqual(fila["activos"], del_rol.filter(usuario__activo=True).count())
        self.assertEqual(por_rol[0]["etiqueta"], "Administrador")

    def test_un_usuario_con_dos_roles_cuenta_en_ambos(self):
        antes = {fila["rol"]: fila["total"] for fila in self.client.get(self.url).data["usuarios_por_rol"]}
        crear_usuario("otro.multi@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)

        despues = {fila["rol"]: fila["total"] for fila in self.client.get(self.url).data["usuarios_por_rol"]}

        self.assertEqual(despues["COMITE"], antes["COMITE"] + 1)
        self.assertEqual(despues["AUTOR"], antes["AUTOR"] + 1)
        self.assertEqual(despues["ADMIN"], antes["ADMIN"])

    def test_articulos_por_estado_trae_todos_los_estados_incluso_en_cero(self):
        respuesta = self.client.get(self.url)

        por_estado = {fila["estado"]: fila["total"] for fila in respuesta.data["articulos_por_estado"]}
        self.assertEqual(list(por_estado), [estado.value for estado in Articulo.Estado])
        self.assertEqual(
            (por_estado["POSTULADO"], por_estado["CON_AVAL_PRESENTACION"], por_estado["RECHAZADO"]),
            (2, 1, 1),
        )
        self.assertEqual(por_estado["DESHABILITADO"], 0)
    # ---------------------------------------------- Filtro por conferencia
    def test_con_conferencia_los_articulos_son_solo_de_esa_edicion(self):
        respuesta = self.client.get(self.url, {"conferencia": self.vigente.id})

        self.assertEqual(respuesta.data["conferencia"], {"id": self.vigente.id, "nombre": "Nexo 2027"})
        self.assertEqual(respuesta.data["kpis"]["articulos"], 3)
        por_estado = {fila["estado"]: fila["total"] for fila in respuesta.data["articulos_por_estado"]}
        self.assertEqual(por_estado["RECHAZADO"], 0)
        # La actividad también: este mes se postularon 3 en la vigente (4 en total).
        self.assertEqual(respuesta.data["actividad_mensual"][-1]["articulos_postulados"], 3)
        # Los usuarios no dependen de la edición.
        self.assertEqual(respuesta.data["kpis"]["usuarios_totales"], Usuario.objects.count())

    def test_una_conferencia_que_no_existe_devuelve_400(self):
        for valor in ("abc", 99999):
            with self.subTest(valor=valor):
                respuesta = self.client.get(self.url, {"conferencia": valor})

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("conferencia", respuesta.data)

    # ---------------------------------------------- Actividad mensual
    def test_actividad_de_los_ultimos_6_meses_en_orden(self):
        meses = meses_recientes()
        Usuario.objects.filter(pk=self.comite.pk).update(fecha_registro=a_mitad_de_mes(meses[-3]))
        Articulo.objects.filter(titulo="Uno").update(fecha_postulacion=a_mitad_de_mes(meses[-2]))
        # Un registro de hace más de 6 meses no entra en la gráfica.
        hace_un_anio = meses[0].replace(year=meses[0].year - 1)
        Usuario.objects.filter(pk=self.autor.pk).update(fecha_registro=a_mitad_de_mes(hace_un_anio))

        actividad = self.client.get(self.url).data["actividad_mensual"]

        self.assertEqual([fila["mes"] for fila in actividad], [mes.strftime("%Y-%m") for mes in meses])
        self.assertEqual(len(actividad), MESES_ACTIVIDAD)
        self.assertEqual(actividad[-1]["mes"], timezone.localdate().strftime("%Y-%m"))
        self.assertEqual(actividad[-3]["usuarios_registrados"], 1)
        self.assertEqual(actividad[-2]["articulos_postulados"], 1)
        total_registrados = sum(fila["usuarios_registrados"] for fila in actividad)
        self.assertEqual(total_registrados, Usuario.objects.count() - 1)  # el de hace un año no

    # ---------------------------------------------- CP-38b: permisos
    def test_solo_el_administrador_puede_verlo(self):
        for usuario in (self.autor, self.comite):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.client.get(self.url).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.multirol)
        self.assertEqual(
            self.client.get(self.url, HTTP_X_ROL_ACTIVO="AUTOR").status_code, status.HTTP_403_FORBIDDEN
        )
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    # ---------------------------------------------- Rendimiento (criterio 2)
    def test_el_numero_de_consultas_no_crece_con_los_datos(self):
        with CaptureQueriesContext(connection) as pocos:
            self.client.get(self.url)
        linea = LineaTematica.objects.order_by("id").first()
        for numero in range(30):
            autor = crear_usuario(f"masivo{numero}@ejemplo.com", Rol.Nombre.AUTOR)
            crear_articulo(self.vigente, linea, autor, f"Masivo {numero}")
        with CaptureQueriesContext(connection) as muchos:
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.data["kpis"]["articulos"], Articulo.objects.count())
        self.assertEqual(len(muchos), len(pocos))

    def test_responde_en_menos_de_1_5_segundos(self):
        inicio = reloj.perf_counter()
        respuesta = self.client.get(self.url)
        duracion = reloj.perf_counter() - inicio

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertLess(duracion, 1.5)