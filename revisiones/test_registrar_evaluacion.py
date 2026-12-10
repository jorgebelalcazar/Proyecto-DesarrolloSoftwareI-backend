"""
Pruebas del registro de la evaluación del jurado (HU-28).

Endpoint: POST /api/revisiones/{id}/evaluar/

Cubren los casos de prueba de QA:
  - CP-24a (HU-28.3a): una evaluación completa dentro del plazo cierra la
    revisión como COMPLETADA, con sus puntajes, comentarios y decisión.
  - CP-24b (HU-28.3b): se rechazan (400) los puntajes fuera de rango, los
    comentarios vacíos y la evaluación después del plazo, sin guardar nada.
Y además: rúbrica incompleta, criterios ajenos o repetidos, decisión
inválida, revisión ya completada, artículo fuera de revisión, permisos, la
revisión de otro jurado (404), el conteo para el veredicto (HU-29) y dos
jurados que entregan al mismo tiempo.
"""

import threading
import time
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado
from conferencias.models import Conferencia, CriterioEvaluacion
from core.models import LineaTematica
from usuarios.models import Rol

from . import evaluacion
from .models import Calificacion, Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario


def url_evaluar(revision):
    return reverse("revisiones:evaluar", args=[revision.id])


class RegistrarEvaluacionTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurado_1 = crear_usuario("jurado1@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurado_2 = crear_usuario("jurado2@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurado_3 = crear_usuario("jurado3@ejemplo.com", Rol.Nombre.COMITE)
        cls.conferencia = crear_conferencia()  # postulación cerrada, revisión abierta
        cls.originalidad = CriterioEvaluacion.objects.create(
            conferencia=cls.conferencia, nombre="Originalidad", puntaje_maximo=20
        )
        cls.metodologia = CriterioEvaluacion.objects.create(
            conferencia=cls.conferencia, nombre="Metodología", puntaje_maximo=30
        )

    def setUp(self):
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
            estado=Articulo.Estado.EN_REVISION,
        )
        self.revision_1, self.revision_2, self.revision_3 = (
            Revision.objects.create(articulo=self.articulo, revisor=j)
            for j in (self.jurado_1, self.jurado_2, self.jurado_3)
        )
        self.client.force_authenticate(user=self.jurado_1)

    # ------------------------------------------------------------- Ayudas
    def datos(self, decision="ACEPTADO", **cambios):
        datos = {
            "calificaciones": [
                {"criterio": self.originalidad.id, "puntaje": 18},
                {"criterio": self.metodologia.id, "puntaje": 27},
            ],
            "comentarios": "Excelente rigor metodológico y aporte claro.",
            "decision": decision,
        }
        datos.update(cambios)
        return datos

    def evaluar(self, revision=None, **datos):
        return self.client.post(url_evaluar(revision or self.revision_1), datos or self.datos(), format="json")

    def assert_nada_guardado(self, revision=None):
        revision = revision or self.revision_1
        revision.refresh_from_db()
        self.assertEqual(revision.estado, Revision.Estado.PENDIENTE)
        self.assertFalse(Calificacion.objects.filter(revision=revision).exists())

    # --------------------------------------------- CP-24a: registro exitoso
    def test_cp24a_evaluacion_completa_cierra_la_revision(self):
        respuesta = self.evaluar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.revision_1.refresh_from_db()
        self.assertEqual(self.revision_1.estado, Revision.Estado.COMPLETADA)
        self.assertEqual(self.revision_1.decision, Revision.Decision.ACEPTADO)
        self.assertEqual(self.revision_1.comentarios, "Excelente rigor metodológico y aporte claro.")
        self.assertIsNotNone(self.revision_1.fecha_entrega)
        self.assertEqual(
            dict(self.revision_1.calificaciones.values_list("criterio_id", "puntaje")),
            {self.originalidad.id: 18, self.metodologia.id: 27},
        )

    def test_respuesta_trae_puntajes_total_y_conteo(self):
        datos = self.evaluar().data

        self.assertEqual((datos["puntaje_total"], datos["puntaje_maximo_total"]), (45, 50))
        self.assertEqual(
            [(c["nombre"], c["puntaje"]) for c in datos["calificaciones"]],
            [("Originalidad", 18), ("Metodología", 27)],
        )
        self.assertEqual(datos["veredicto"]["evaluaciones_completadas"], 1)
        self.assertFalse(datos["veredicto"]["listo_para_veredicto"])
        self.assertTrue(str(datos["fecha_entrega"]).endswith("-05:00"))

    def test_la_tercera_evaluacion_deja_listo_el_veredicto(self):
        for revision, jurado in ((self.revision_1, self.jurado_1), (self.revision_2, self.jurado_2)):
            self.client.force_authenticate(user=jurado)
            self.evaluar(revision)
        self.client.force_authenticate(user=self.jurado_3)

        veredicto = self.evaluar(self.revision_3).data["veredicto"]

        self.assertEqual(veredicto["evaluaciones_completadas"], 3)
        self.assertTrue(veredicto["listo_para_veredicto"])
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.APROBADO)
        self.assertEqual(HistorialEstado.objects.filter(articulo=self.articulo).count(), 1)

    def test_el_tercer_voto_consolida_mayoria_mixta_y_registra_traza(self):
        """El endpoint aplica 2 de 3 al guardar la última evaluación."""
        decisiones = [
            (self.revision_1, self.jurado_1, "ACEPTADO"),
            (self.revision_2, self.jurado_2, "RECHAZADO"),
            (self.revision_3, self.jurado_3, "ACEPTADO"),
        ]
        respuesta = None
        for revision, jurado, decision in decisiones:
            self.client.force_authenticate(user=jurado)
            respuesta = self.evaluar(revision, **self.datos(decision=decision))

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["veredicto"]["veredicto"], Articulo.Estado.APROBADO)
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.APROBADO)
        historial = HistorialEstado.objects.get(articulo=self.articulo)
        self.assertEqual(historial.estado_anterior, Articulo.Estado.EN_REVISION)
        self.assertEqual(historial.estado_nuevo, Articulo.Estado.APROBADO)

    def test_los_comentarios_se_guardan_sin_espacios_sobrantes(self):
        self.evaluar(**self.datos(comentarios="   Buen trabajo.   "))

        self.revision_1.refresh_from_db()
        self.assertEqual(self.revision_1.comentarios, "Buen trabajo.")

    # ---------------------------------------- CP-24b: validaciones (400)
    def test_cp24b_puntaje_fuera_de_rango_no_guarda_nada(self):
        casos = {
            "mayor al máximo": 31,
            "negativo": -1,
        }
        for caso, puntaje in casos.items():
            with self.subTest(caso=caso):
                datos = self.datos(calificaciones=[
                    {"criterio": self.originalidad.id, "puntaje": 18},
                    {"criterio": self.metodologia.id, "puntaje": puntaje},
                ])

                respuesta = self.evaluar(**datos)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assert_nada_guardado()

    def test_cp24b_comentarios_vacios_o_ausentes(self):
        for comentarios in ("", "    "):
            with self.subTest(comentarios=repr(comentarios)):
                respuesta = self.evaluar(**self.datos(comentarios=comentarios))

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("comentarios", respuesta.data)
        self.assert_nada_guardado()

    def test_cp24b_despues_del_plazo_de_revision(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(
            limite_revision=timezone.now() - timedelta(minutes=1)
        )

        respuesta = self.evaluar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("venció", respuesta.data["detail"])
        self.assert_nada_guardado()
    def test_rubrica_incompleta_ajena_o_repetida(self):
        otra = crear_conferencia()
        ajeno = CriterioEvaluacion.objects.create(conferencia=otra, nombre="Ajeno", puntaje_maximo=10)
        casos = {
            "falta un criterio": [{"criterio": self.originalidad.id, "puntaje": 18}],
            "criterio de otra edición": [
                {"criterio": self.originalidad.id, "puntaje": 18},
                {"criterio": self.metodologia.id, "puntaje": 27},
                {"criterio": ajeno.id, "puntaje": 5},
            ],
            "criterio repetido": [
                {"criterio": self.originalidad.id, "puntaje": 18},
                {"criterio": self.originalidad.id, "puntaje": 10},
            ],
            "lista vacía": [],
        }
        for caso, calificaciones in casos.items():
            with self.subTest(caso=caso):
                respuesta = self.evaluar(**self.datos(calificaciones=calificaciones))

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_nada_guardado()

    def test_falta_criterio_indica_su_nombre(self):
        respuesta = self.evaluar(**self.datos(calificaciones=[{"criterio": self.originalidad.id, "puntaje": 18}]))

        self.assertIn("Metodología", respuesta.data["detail"])

    def test_decision_invalida(self):
        respuesta = self.evaluar(**self.datos(decision="APROBADO"))

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("decision", respuesta.data)

    def test_conferencia_sin_rubrica(self):
        CriterioEvaluacion.objects.filter(conferencia=self.conferencia).delete()

        respuesta = self.evaluar(**self.datos(calificaciones=[{"criterio": 1, "puntaje": 1}]))

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("no tiene criterios", respuesta.data["detail"])

    # ------------------------------------------- Estados que no se evalúan
    def test_una_revision_completada_no_se_vuelve_a_evaluar(self):
        self.evaluar()

        respuesta = self.evaluar(**self.datos(decision="RECHAZADO"))

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.revision_1.refresh_from_db()
        self.assertEqual(self.revision_1.decision, Revision.Decision.ACEPTADO)

    def test_articulo_fuera_de_revision(self):
        for estado in (Articulo.Estado.POSTULADO, Articulo.Estado.APROBADO):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.evaluar()

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("no admite evaluaciones", respuesta.data["detail"])
        self.assert_nada_guardado()

    # ---------------------------------------------------------- Permisos
    def test_la_revision_de_otro_jurado_responde_404(self):
        respuesta = self.evaluar(self.revision_2)

        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)
        self.assert_nada_guardado(self.revision_2)

    def test_revision_inexistente_responde_404(self):
        respuesta = self.client.post(
            reverse("revisiones:evaluar", args=[99999]), self.datos(), format="json"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)

    def test_sin_autenticar_responde_401(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.evaluar().status_code, status.HTTP_401_UNAUTHORIZED)

    def test_rol_activo_distinto_de_comite_responde_403(self):
        self.jurado_1.asignar_rol(Rol.Nombre.AUTOR)

        respuesta = self.client.post(
            url_evaluar(self.revision_1), self.datos(), format="json", HTTP_X_ROL_ACTIVO="AUTOR"
        )

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_put_no_esta_permitido(self):
        respuesta = self.client.put(url_evaluar(self.revision_1), self.datos(), format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    # ------------------------------------------- Integración con la HU-27
    def test_despues_de_evaluar_la_bandeja_la_muestra_completada(self):
        self.evaluar()

        with patch("revisiones.views.crear_urls_firmadas_pdf", return_value={}):
            fila = self.client.get(reverse("revisiones:mis-asignaciones")).data["results"][0]

        self.assertEqual(fila["estado_revision"], "COMPLETADA")
        self.assertFalse(fila["puede_evaluar"])


@skipUnless(connection.vendor == "postgresql", "El bloqueo de filas solo se prueba en PostgreSQL.")
class EvaluacionesSimultaneasTests(TransactionTestCase):
    """
    Dos jurados entregan al mismo tiempo las dos últimas evaluaciones.

    Con el artículo bloqueado, el segundo espera al primero y SIEMPRE uno
    de los dos ve las 3 completadas: el veredicto de la HU-29 se dispara.
    Se ejecuta con PostgreSQL (SQLite no bloquea filas).
    """
    
    # TransactionTestCase vacía la base de datos al terminar, incluidos los
    # roles y las líneas temáticas que cargan las migraciones. Con esto se
    # restauran al empezar, sin importar qué prueba corrió antes.
    serialized_rollback = True

    def test_uno_de_los_dos_ve_las_3_completadas(self):
        conferencia = crear_conferencia()
        criterio = CriterioEvaluacion.objects.create(
            conferencia=conferencia, nombre="Originalidad", puntaje_maximo=10
        )
        autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        jurados = [crear_usuario(f"j{n}@ejemplo.com", Rol.Nombre.COMITE) for n in range(3)]
        articulo = Articulo.objects.create(
            conferencia=conferencia, linea_tematica=LineaTematica.objects.first(),
            autor_responsable=autor, titulo="T", resumen="R.", palabras_clave="IA",
            estado=Articulo.Estado.EN_REVISION,
        )
        revisiones = [Revision.objects.create(articulo=articulo, revisor=j) for j in jurados]
        Revision.objects.filter(pk=revisiones[0].pk).update(
            estado="COMPLETADA", decision="ACEPTADO", fecha_entrega=timezone.now()
        )
        datos = {"calificaciones": [{"criterio": criterio.id, "puntaje": 5}],
                 "comentarios": "Bien.", "decision": "ACEPTADO"}

        # Se demora el conteo para que las dos transacciones se crucen.
        original = evaluacion.verificar_consolidacion_veredicto

        def conteo_lento(articulo, usuario):
            time.sleep(0.5)
            return original(articulo, usuario)

        resultados = []

        def evaluar(revision, jurado):
            try:
                resultados.append(evaluacion.registrar_evaluacion(revision.id, jurado, datos)["veredicto"])
            finally:
                connection.close()

        with patch.object(evaluacion, "verificar_consolidacion_veredicto", conteo_lento):
            hilos = [threading.Thread(target=evaluar, args=(revisiones[i], jurados[i])) for i in (1, 2)]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join()

        self.assertEqual(sorted(r["evaluaciones_completadas"] for r in resultados), [2, 3])
        self.assertTrue(any(r["listo_para_veredicto"] for r in resultados))
        # Y el veredicto de la HU-29 se aplicó exactamente una vez.
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.APROBADO)
        self.assertEqual(HistorialEstado.objects.filter(articulo=articulo).count(), 1)
        