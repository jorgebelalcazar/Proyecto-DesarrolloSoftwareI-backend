"""
Pruebas de la agenda general (HU-39.1b).

Endpoint: GET /api/agenda/

Cubren:
  - CP-36b (HU-39.3b): filtros combinados día + sala + línea temática; cada
    combinación devuelve exactamente las sesiones que le corresponden.
  - Filtros inválidos (fecha mal escrita, sala o línea inexistente) -> 400.
  - Visibilidad (CP-35, HU-38.3a): con la agenda en borrador, un Autor recibe
    404; el Comité y el Administrador la ven para revisarla.
  - Solo datos públicos: títulos y nombres de autores, sin correos.
  - Rendimiento (criterio 2): número fijo de consultas sin importar cuántas
    sesiones haya, y respuesta en menos de 1.5 s con 100 ponencias.
"""

import time as reloj
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import AutorArticulo
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Presentacion, Sala, Sesion
from .test_editar_agenda import crear_articulo
from .test_salas import crear_conferencia, crear_usuario


class AgendaGeneralTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """
        Agenda publicada con 3 sesiones y 4 ponencias:
          - s1: día 1, Sala 1, línea 1, franjas 0 y 1 (2 ponencias);
          - s2: día 1, Sala 2, línea 2, franja 0 (1 ponencia);
          - s3: día 2, Sala 1, línea 2, franja 0 (1 ponencia).
        """
        cls.autor = crear_usuario("autor.hu39@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite.hu39@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu39@ejemplo.com", Rol.Nombre.ADMIN)
        cls.multirol = crear_usuario("multi.hu39@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)

        cls.conferencia = crear_conferencia(90)
        Conferencia.objects.filter(pk=cls.conferencia.pk).update(agenda_publicada=True)
        cls.dias = dias_de_la_agenda(cls.conferencia)
        cls.franjas = franjas_de_la_jornada(cls.conferencia)
        cls.sala_1 = Sala.objects.create(conferencia=cls.conferencia, nombre="Sala 1", capacidad=40)
        cls.sala_2 = Sala.objects.create(conferencia=cls.conferencia, nombre="Sala 2", capacidad=40)
        cls.linea_1, cls.linea_2 = LineaTematica.objects.order_by("id")[:2]

        cls.s1 = cls.sesion(cls.dias[0], cls.sala_1, cls.linea_1, ["Redes neuronales", "Visión artificial"])
        cls.s2 = cls.sesion(cls.dias[0], cls.sala_2, cls.linea_2, ["Microservicios"])
        cls.s3 = cls.sesion(cls.dias[1], cls.sala_1, cls.linea_2, ["Pruebas de software"])

        primera = Presentacion.objects.get(articulo__titulo="Redes neuronales").articulo
        for orden, (nombre, correo) in enumerate(
            [("Luis Gómez", "luis@externo.org"), ("María Díaz", "maria@externo.org")], start=1
        ):
            AutorArticulo.objects.create(
                articulo=primera, orden=orden, nombre_completo=nombre, afiliacion="U", correo=correo,
            )

    @classmethod
    def sesion(cls, dia, sala, linea, titulos, estado="PUBLICADA"):
        """Crea una sesión con una ponencia por título, en franjas seguidas desde la primera."""
        sesion = Sesion.objects.create(
            conferencia=cls.conferencia, sala=sala, linea_tematica=linea, titulo=f"Sesión {linea.nombre}",
            fecha=dia, hora_inicio=cls.franjas[0][0], hora_fin=cls.franjas[len(titulos) - 1][1],
            estado=estado,
        )
        for orden, titulo in enumerate(titulos):
            Presentacion.objects.create(
                sesion=sesion, articulo=crear_articulo(cls.conferencia, linea, cls.autor, titulo),
                sala=sala, fecha=dia, hora_inicio=cls.franjas[orden][0], hora_fin=cls.franjas[orden][1],
                orden=orden + 1, estado=estado,
            )
        return sesion

    def setUp(self):
        self.url = reverse("agenda:agenda-general")
        self.client.force_authenticate(user=self.autor)

    def ids(self, respuesta):
        """Ids de las sesiones de la respuesta, en el orden en que llegaron."""
        return [sesion["id"] for sesion in respuesta.data["sesiones"]]

    # ------------------------------------------------ Agenda publicada
    def test_un_autor_ve_la_agenda_publicada_en_orden(self):
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertTrue(respuesta.data["agenda_publicada"])
        self.assertEqual(respuesta.data["total_presentaciones"], 4)
        # Por día, hora y sala: s1 y s2 (día 1, Sala 1 antes que Sala 2) y s3 (día 2).
        self.assertEqual(self.ids(respuesta), [self.s1.id, self.s2.id, self.s3.id])

    def test_trae_las_pestanas_de_lunes_a_viernes_y_las_opciones_de_los_filtros(self):
        respuesta = self.client.get(self.url, {"dia": self.dias[1].isoformat()})

        # No dependen del filtro: son las pestañas y los selectores.
        self.assertEqual([dia["fecha"] for dia in respuesta.data["dias"]], self.dias)
        nombres = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes")
        self.assertEqual(
            [dia["dia_semana"] for dia in respuesta.data["dias"]],
            [nombres[dia.weekday()] for dia in self.dias],
        )
        self.assertEqual(
            respuesta.data["salas"],
            [{"id": self.sala_1.id, "nombre": "Sala 1"}, {"id": self.sala_2.id, "nombre": "Sala 2"}],
        )
        self.assertEqual(len(respuesta.data["lineas_tematicas"]), 5)

    def test_cada_ponencia_trae_solo_datos_publicos(self):
        respuesta = self.client.get(self.url, {"sala": self.sala_1.id, "dia": self.dias[0].isoformat()})

        sesion = respuesta.data["sesiones"][0]
        self.assertEqual(sesion["sala"], {"id": self.sala_1.id, "nombre": "Sala 1"})
        self.assertEqual(sesion["linea_tematica"], {"id": self.linea_1.id, "nombre": self.linea_1.nombre})
        ponencia = sesion["presentaciones"][0]
        self.assertEqual(
            set(ponencia), {"id", "articulo_id", "titulo", "autores", "hora_inicio", "hora_fin", "orden"}
        )
        self.assertEqual(ponencia["titulo"], "Redes neuronales")
        # Autor responsable primero y coautores en su orden de firma.
        self.assertEqual(ponencia["autores"], ["Ana Prueba", "Luis Gómez", "María Díaz"])
        self.assertEqual(ponencia["hora_inicio"], self.franjas[0][0].strftime("%H:%M"))
        self.assertNotIn("@", str(respuesta.data))
    # ------------------------------------------------ CP-36b: filtros combinados
    def test_filtros_combinados_dia_sala_y_linea(self):
        dia_1, dia_2 = self.dias[0].isoformat(), self.dias[1].isoformat()
        casos = [
            ({}, [self.s1, self.s2, self.s3]),
            ({"dia": dia_1}, [self.s1, self.s2]),
            ({"sala": self.sala_1.id}, [self.s1, self.s3]),
            ({"linea_tematica": self.linea_2.id}, [self.s2, self.s3]),
            ({"dia": dia_1, "sala": self.sala_1.id}, [self.s1]),
            ({"dia": dia_1, "sala": self.sala_1.id, "linea_tematica": self.linea_1.id}, [self.s1]),
            ({"dia": dia_2, "linea_tematica": self.linea_2.id}, [self.s3]),
            ({"dia": dia_1, "sala": self.sala_2.id, "linea_tematica": self.linea_1.id}, []),
        ]
        for filtros, esperadas in casos:
            with self.subTest(filtros=filtros):
                respuesta = self.client.get(self.url, filtros)

                self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
                self.assertEqual(self.ids(respuesta), [sesion.id for sesion in esperadas])
                self.assertEqual(
                    respuesta.data["total_presentaciones"],
                    sum(sesion.presentaciones.count() for sesion in esperadas),
                )

    def test_un_filtro_con_un_valor_que_no_existe_devuelve_400(self):
        casos = [
            ("dia", "2027-13-40"),
            ("sala", 99999),
            ("linea_tematica", 99999),
            ("linea_tematica", "abc"),
        ]
        for parametro, valor in casos:
            with self.subTest(parametro=parametro, valor=valor):
                respuesta = self.client.get(self.url, {parametro: valor})

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(parametro, respuesta.data)

    # ------------------------------------------------ Borrador (CP-35)
    def test_con_la_agenda_en_borrador_un_autor_recibe_404(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=False)

        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIn("aún no ha sido publicada", str(respuesta.data["detail"]))

    def test_el_comite_y_el_admin_revisan_el_borrador(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=False)
        Sesion.objects.update(estado="BORRADOR")

        for usuario in (self.comite, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                respuesta = self.client.get(self.url)

                self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
                self.assertFalse(respuesta.data["agenda_publicada"])
                self.assertEqual(respuesta.data["sesiones"][0]["estado"], "BORRADOR")

    def test_el_borrador_depende_del_rol_activo(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=False)
        self.client.force_authenticate(user=self.multirol)

        como_comite = self.client.get(self.url, HTTP_X_ROL_ACTIVO="COMITE")
        como_autor = self.client.get(self.url, HTTP_X_ROL_ACTIVO="AUTOR")
        sin_encabezado = self.client.get(self.url)  # dos roles y ninguno elegido

        self.assertEqual(como_comite.status_code, status.HTTP_200_OK)
        self.assertEqual(como_autor.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(sin_encabezado.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------ Acceso
    def test_sin_token_401_y_rol_ajeno_403(self):
        ajeno = self.client.get(self.url, HTTP_X_ROL_ACTIVO="COMITE")  # el autor no es comité
        self.client.force_authenticate(user=None)
        sin_token = self.client.get(self.url)

        self.assertEqual(ajeno.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(sin_token.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_sin_edicion_vigente_devuelve_404(self):
        with patch.object(Conferencia.objects, "vigente", return_value=None):
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------ Rendimiento (criterio 2)
    def llenar_agenda(self):
        """Llena todos los días, salas y franjas: 100 ponencias con coautores."""
        Sesion.objects.all().delete()
        franjas = self.franjas[:10]
        for dia in self.dias:
            for sala in (self.sala_1, self.sala_2):
                sesion = Sesion.objects.create(
                    conferencia=self.conferencia, sala=sala, linea_tematica=self.linea_1,
                    titulo="Sesión llena", fecha=dia,
                    hora_inicio=franjas[0][0], hora_fin=franjas[-1][1], estado="PUBLICADA",
                )
                for orden, (inicio, fin) in enumerate(franjas, start=1):
                    articulo = crear_articulo(
                        self.conferencia, self.linea_1, self.autor, f"Ponencia {dia} {sala.id} {orden}",
                        coautores=[f"coautor{orden}@externo.org"],
                    )
                    Presentacion.objects.create(
                        sesion=sesion, articulo=articulo, sala=sala, fecha=dia,
                        hora_inicio=inicio, hora_fin=fin, orden=orden, estado="PUBLICADA",
                    )

    def test_el_numero_de_consultas_no_crece_con_la_agenda(self):
        with CaptureQueriesContext(connection) as pocas:
            self.client.get(self.url)
        self.llenar_agenda()
        with CaptureQueriesContext(connection) as muchas:
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.data["total_presentaciones"], len(self.dias) * 2 * 10)
        self.assertEqual(len(muchas), len(pocas))

    def test_responde_en_menos_de_1_5_segundos_con_filtros_combinados(self):
        self.llenar_agenda()
        filtros = {"dia": self.dias[0].isoformat(), "sala": self.sala_1.id, "linea_tematica": self.linea_1.id}

        inicio = reloj.perf_counter()
        completa = self.client.get(self.url)
        filtrada = self.client.get(self.url, filtros)
        duracion = reloj.perf_counter() - inicio

        self.assertEqual((completa.status_code, filtrada.status_code), (200, 200))
        self.assertEqual(filtrada.data["total_presentaciones"], 10)
        self.assertLess(duracion, 1.5)