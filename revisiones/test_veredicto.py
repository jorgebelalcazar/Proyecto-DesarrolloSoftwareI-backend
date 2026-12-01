"""
Pruebas del veredicto automático por mayoría (HU-29).

Cubren:
  - La regla de mayoría en sus 4 escenarios: 3-0 y 2-1 -> APROBADO;
    1-2 y 0-3 -> RECHAZADO (función pura decidir_por_mayoria).
  - La consolidación: con las 3 evaluaciones, el artículo cambia de estado
    y queda UNA fila en el historial con el conteo real de votos.
  - Lo que NO debe pasar: decidir con evaluaciones pendientes, repetir el
    cambio si ya hay veredicto, o cambiar un artículo que no está EN_REVISION.
  - La atomicidad: si falla el historial, no cambia el estado.
  - El flujo completo por el endpoint de la HU-28.
"""

from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado
from conferencias.models import CriterioEvaluacion
from core.models import LineaTematica
from usuarios.models import Rol

from .evaluacion import decidir_por_mayoria, verificar_consolidacion_veredicto
from .models import Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario

ACEPTADO, RECHAZADO = Revision.Decision.ACEPTADO, Revision.Decision.RECHAZADO

# (decisiones de los 3 jurados, veredicto esperado, aceptaciones)
ESCENARIOS = {
    "3-0": ([ACEPTADO, ACEPTADO, ACEPTADO], Articulo.Estado.APROBADO, 3),
    "2-1": ([ACEPTADO, RECHAZADO, ACEPTADO], Articulo.Estado.APROBADO, 2),
    "1-2": ([RECHAZADO, ACEPTADO, RECHAZADO], Articulo.Estado.RECHAZADO, 1),
    "0-3": ([RECHAZADO, RECHAZADO, RECHAZADO], Articulo.Estado.RECHAZADO, 0),
}


class DecidirPorMayoriaTests(TestCase):
    def test_los_cuatro_escenarios(self):
        for escenario, (decisiones, esperado, aceptaciones) in ESCENARIOS.items():
            with self.subTest(escenario=escenario):
                self.assertEqual(decidir_por_mayoria(decisiones), (esperado, aceptaciones))


class ConsolidarVeredictoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurados = [crear_usuario(f"jurado{n}@ejemplo.com", Rol.Nombre.COMITE) for n in (1, 2, 3)]
        cls.conferencia = crear_conferencia()  # postulación cerrada, revisión abierta

    def setUp(self):
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
            estado=Articulo.Estado.EN_REVISION,
        )
        self.revisiones = [
            Revision.objects.create(articulo=self.articulo, revisor=jurado) for jurado in self.jurados
        ]

    # ------------------------------------------------------------- Ayudas
    def completar(self, decisiones):
        """Deja COMPLETADA una revisión por cada decisión, en orden."""
        for revision, decision in zip(self.revisiones, decisiones):
            Revision.objects.filter(pk=revision.pk).update(
                estado=Revision.Estado.COMPLETADA, decision=decision,
                comentarios="Comentario.", fecha_entrega=timezone.now(),
            )

    def consolidar(self):
        return verificar_consolidacion_veredicto(self.articulo, self.jurados[2])

    def historial(self):
        return HistorialEstado.objects.filter(articulo=self.articulo)

    # ------------------------------------------- Con las 3 evaluaciones
    def test_aplica_el_veredicto_de_cada_escenario(self):
        for escenario, (decisiones, esperado, aceptaciones) in ESCENARIOS.items():
            with self.subTest(escenario=escenario):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=Articulo.Estado.EN_REVISION)
                self.historial().delete()
                self.completar(decisiones)

                resultado = self.consolidar()

                self.assertEqual(resultado["veredicto"], esperado)
                self.assertEqual(resultado["aceptaciones"], aceptaciones)
                self.assertEqual(resultado["estado_articulo"], esperado)
                self.articulo.refresh_from_db()
                self.assertEqual(self.articulo.estado, esperado)

    def test_deja_una_fila_en_el_historial_con_el_conteo_real(self):
        self.completar(ESCENARIOS["3-0"][0])

        self.consolidar()

        fila = self.historial().get()
        self.assertEqual((fila.estado_anterior, fila.estado_nuevo), ("EN_REVISION", "APROBADO"))
        self.assertEqual(fila.usuario, self.jurados[2])
        self.assertIn("3 de 3 jurados aceptaron", fila.observacion)
    # -------------------------------------------- Lo que NO debe pasar
    def test_no_decide_con_evaluaciones_pendientes(self):
        self.completar([ACEPTADO, ACEPTADO])  # la tercera sigue PENDIENTE

        resultado = self.consolidar()

        self.assertFalse(resultado["listo_para_veredicto"])
        self.assertEqual(resultado["evaluaciones_completadas"], 2)
        self.assertIsNone(resultado["veredicto"])
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.EN_REVISION)
        self.assertFalse(self.historial().exists())

    def test_ejecutarlo_dos_veces_no_repite_el_cambio(self):
        self.completar(ESCENARIOS["2-1"][0])

        primera = self.consolidar()
        segunda = self.consolidar()

        self.assertEqual(primera["veredicto"], segunda["veredicto"])
        self.assertEqual(self.historial().count(), 1)

    def test_solo_cambia_un_articulo_en_revision(self):
        self.completar(ESCENARIOS["0-3"][0])
        self.articulo.deshabilitar(self.jurados[0], "Plagio comprobado.")
        filas_antes = self.historial().count()

        resultado = self.consolidar()

        self.assertEqual(resultado["estado_articulo"], Articulo.Estado.DESHABILITADO)
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.DESHABILITADO)
        self.assertEqual(self.historial().count(), filas_antes)

    def test_si_falla_el_historial_no_cambia_el_estado(self):
        self.completar(ESCENARIOS["1-2"][0])

        with patch.object(HistorialEstado.objects, "create", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                self.consolidar()

        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.EN_REVISION)
        self.assertFalse(self.historial().exists())


class VeredictoPorElEndpointTests(APITestCase):
    """El flujo completo: tres jurados evalúan por POST /api/revisiones/{id}/evaluar/."""

    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurados = [crear_usuario(f"jurado{n}@ejemplo.com", Rol.Nombre.COMITE) for n in (1, 2, 3)]
        cls.conferencia = crear_conferencia()
        cls.criterio = CriterioEvaluacion.objects.create(
            conferencia=cls.conferencia, nombre="Originalidad", puntaje_maximo=20
        )

    def setUp(self):
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
            estado=Articulo.Estado.EN_REVISION,
        )
        self.revisiones = [
            Revision.objects.create(articulo=self.articulo, revisor=jurado) for jurado in self.jurados
        ]

    def evaluar(self, indice, decision):
        self.client.force_authenticate(user=self.jurados[indice])
        return self.client.post(
            reverse("revisiones:evaluar", args=[self.revisiones[indice].id]),
            {"calificaciones": [{"criterio": self.criterio.id, "puntaje": 15}],
             "comentarios": "Retroalimentación.", "decision": decision},
            format="json",
        )

    def test_la_tercera_evaluacion_dicta_el_veredicto(self):
        self.evaluar(0, RECHAZADO)
        segunda = self.evaluar(1, RECHAZADO)
        tercera = self.evaluar(2, ACEPTADO)

        self.assertIsNone(segunda.data["veredicto"]["veredicto"])
        self.assertEqual(tercera.status_code, status.HTTP_200_OK)
        self.assertEqual(tercera.data["veredicto"]["veredicto"], Articulo.Estado.RECHAZADO)
        self.assertEqual(tercera.data["veredicto"]["aceptaciones"], 1)
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.RECHAZADO)

    def test_despues_del_veredicto_no_se_admiten_mas_evaluaciones(self):
        for indice in range(3):
            self.evaluar(indice, ACEPTADO)
        # Un cuarto jurado agregado por error no puede reabrir el artículo.
        tarde = crear_usuario("tarde@ejemplo.com", Rol.Nombre.COMITE)
        tardia = Revision.objects.create(articulo=self.articulo, revisor=tarde)

        self.client.force_authenticate(user=tarde)
        respuesta = self.client.post(
            reverse("revisiones:evaluar", args=[tardia.id]),
            {"calificaciones": [{"criterio": self.criterio.id, "puntaje": 1}],
             "comentarios": "Tarde.", "decision": RECHAZADO},
            format="json",
        )

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(HistorialEstado.objects.filter(articulo=self.articulo).count(), 1)