"""
Pruebas de la retroalimentación anónima en el detalle del artículo (HU-29.1b).

Endpoint: GET /api/articulos/{id}/   (la ficha de la HU-19)

Cubren:
  - El autor dueño y el Comité ven el veredicto y las 3 evaluaciones.
  - Las evaluaciones son anónimas: "Jurado 1/2/3", sin id, nombre ni correo.
  - Puntajes por criterio, totales y fecha en hora de Colombia.
  - Mientras no hay veredicto, "retroalimentacion" es null.
  - En las fases de aval (HU-30 a HU-34) se sigue viendo, con veredicto APROBADO.
  - Un autor ajeno sigue recibiendo 403 (regla de la HU-19).
"""

import json

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo
from conferencias.models import CriterioEvaluacion
from core.models import LineaTematica
from revisiones.models import Calificacion, Revision
from revisiones.test_asignacion_automatica import crear_conferencia, crear_usuario
from usuarios.models import Rol


class RetroalimentacionArticuloTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Un artículo APROBADO 2-1, con sus 3 evaluaciones y puntajes."""
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.otro_autor = crear_usuario("otro@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurados = [crear_usuario(f"jurado{n}@ejemplo.com", Rol.Nombre.COMITE) for n in (1, 2, 3)]
        conferencia = crear_conferencia()
        originalidad = CriterioEvaluacion.objects.create(
            conferencia=conferencia, nombre="Originalidad", puntaje_maximo=20
        )
        metodologia = CriterioEvaluacion.objects.create(
            conferencia=conferencia, nombre="Metodología", puntaje_maximo=30
        )
        cls.articulo = Articulo.objects.create(
            conferencia=conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=cls.autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
            estado=Articulo.Estado.APROBADO,
        )
        decisiones = ["ACEPTADO", "RECHAZADO", "ACEPTADO"]
        for numero, (jurado, decision) in enumerate(zip(cls.jurados, decisiones), start=1):
            revision = Revision.objects.create(
                articulo=cls.articulo, revisor=jurado,
                estado=Revision.Estado.COMPLETADA, decision=decision,
                comentarios=f"Comentario del jurado {numero}.", fecha_entrega=timezone.now(),
            )
            Calificacion.objects.create(revision=revision, criterio=originalidad, puntaje=10 + numero)
            Calificacion.objects.create(revision=revision, criterio=metodologia, puntaje=20 + numero)

    def consultar_como(self, usuario, rol):
        self.client.force_authenticate(user=usuario)
        return self.client.get(
            reverse("articulos:detalle", args=[self.articulo.pk]), HTTP_X_ROL_ACTIVO=rol
        )

    # --------------------------------------------------- Quién la ve
    def test_el_autor_y_el_comite_ven_el_veredicto_y_las_3_evaluaciones(self):
        for usuario, rol in ((self.autor, "AUTOR"), (self.comite, "COMITE")):
            with self.subTest(rol=rol):
                respuesta = self.consultar_como(usuario, rol)

                self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
                retro = respuesta.data["retroalimentacion"]
                self.assertEqual((retro["veredicto"], retro["veredicto_nombre"]), ("APROBADO", "Aprobado"))
                self.assertEqual(retro["aceptaciones"], 2)
                self.assertEqual(len(retro["evaluaciones"]), 3)

    def test_un_autor_ajeno_recibe_403(self):
        respuesta = self.consultar_como(self.otro_autor, "AUTOR")

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    # ---------------------------------------------------- Anonimato
    def test_las_evaluaciones_son_anonimas_y_en_orden_de_asignacion(self):
        respuesta = self.consultar_como(self.autor, "AUTOR")
        evaluaciones = respuesta.data["retroalimentacion"]["evaluaciones"]

        self.assertEqual(
            [(e["jurado"], e["decision"], e["comentarios"]) for e in evaluaciones],
            [
                ("Jurado 1", "ACEPTADO", "Comentario del jurado 1."),
                ("Jurado 2", "RECHAZADO", "Comentario del jurado 2."),
                ("Jurado 3", "ACEPTADO", "Comentario del jurado 3."),
            ],
        )
        retro = json.dumps(respuesta.json()["retroalimentacion"])
        for jurado in self.jurados:
            with self.subTest(jurado=jurado.correo):
                self.assertNotIn(jurado.correo, retro)
                self.assertNotIn(jurado.nombres, retro)
        for campo in ("revisor", "revisor_id", "id"):
            self.assertNotIn(campo, evaluaciones[0])

    # ------------------------------------------- Puntajes y fechas
    def test_trae_los_puntajes_por_criterio_y_los_totales(self):
        evaluacion = self.consultar_como(self.autor, "AUTOR").data["retroalimentacion"]["evaluaciones"][0]

        self.assertEqual(
            evaluacion["calificaciones"],
            [
                {"criterio": "Originalidad", "puntaje": 11, "puntaje_maximo": 20},
                {"criterio": "Metodología", "puntaje": 21, "puntaje_maximo": 30},
            ],
        )
        self.assertEqual((evaluacion["puntaje_total"], evaluacion["puntaje_maximo_total"]), (32, 50))
        self.assertTrue(str(evaluacion["fecha_entrega"]).endswith("-05:00"))

    def test_tambien_se_muestra_con_veredicto_rechazado(self):
        Articulo.objects.filter(pk=self.articulo.pk).update(estado=Articulo.Estado.RECHAZADO)

        retro = self.consultar_como(self.autor, "AUTOR").data["retroalimentacion"]

        self.assertEqual(retro["veredicto"], "RECHAZADO")

    def test_se_sigue_viendo_en_las_fases_de_aval_con_veredicto_aprobado(self):
        # El autor necesita las observaciones para la versión corregida (HU-30)
        # y la final (HU-32), aunque el estado ya no sea APROBADO.
        for estado in (
            Articulo.Estado.CON_AVAL_PRESENTACION,
            Articulo.Estado.CON_AVAL_PUBLICACION,
            Articulo.Estado.NO_SELECCIONADO,
        ):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                retro = self.consultar_como(self.autor, "AUTOR").data["retroalimentacion"]

                self.assertEqual(
                    (retro["veredicto"], retro["veredicto_nombre"], retro["aceptaciones"]),
                    ("APROBADO", "Aprobado", 2),
                )
                self.assertEqual(len(retro["evaluaciones"]), 3)

    # ------------------------------------------- Sin veredicto: null
    def test_es_null_mientras_no_hay_veredicto(self):
        for estado in (Articulo.Estado.POSTULADO, Articulo.Estado.EN_REVISION):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.consultar_como(self.autor, "AUTOR")

                self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
                self.assertIsNone(respuesta.data["retroalimentacion"])