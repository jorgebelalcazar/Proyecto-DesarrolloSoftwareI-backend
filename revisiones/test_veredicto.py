"""Pruebas del veredicto automático y la retroalimentación de la HU-29."""

from datetime import timedelta
from unittest.mock import patch

from django.db import DatabaseError, IntegrityError
from django.test import TestCase
from django.utils import timezone

from articulos.models import Articulo, HistorialEstado
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .evaluacion import verificar_consolidacion_veredicto
from .models import Revision
from .test_asignacion_automatica import crear_usuario


class VeredictoAutomaticoTests(TestCase):
    """Comprueba la mayoría 2 de 3, la idempotencia y la atomicidad."""

    @classmethod
    def setUpTestData(cls):
        """Crea un autor, tres jurados y los datos mínimos del artículo."""
        cls.autor = crear_usuario("autor-hu29@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurados = [
            crear_usuario(f"jurado{i}-hu29@ejemplo.com", Rol.Nombre.COMITE)
            for i in range(1, 4)
        ]
        ahora = timezone.now()
        hoy = timezone.localdate()
        cls.conferencia = Conferencia.objects.create(
            nombre="Nexo HU-29",
            limite_postulacion=ahora + timedelta(days=10),
            limite_revision=ahora + timedelta(days=20),
            limite_correccion=ahora + timedelta(days=30),
            limite_version_final=ahora + timedelta(days=40),
            fecha_inicio_evento=hoy + timedelta(days=50),
            fecha_fin_evento=hoy + timedelta(days=52),
        )
        cls.linea = LineaTematica.objects.get(nombre="Sistemas Inteligentes")

    def setUp(self):
        """Prepara un artículo en revisión y sus tres asignaciones únicas."""
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=self.linea,
            autor_responsable=self.autor,
            titulo="Artículo de prueba HU-29",
            resumen="Resumen de prueba.",
            palabras_clave="mayoría",
            estado=Articulo.Estado.EN_REVISION,
        )
        self.revisiones = [
            Revision.objects.create(articulo=self.articulo, revisor=jurado)
            for jurado in self.jurados
        ]

    def completar(self, decisiones):
        """Marca las tres revisiones como válidas y completas."""
        for revision, decision in zip(self.revisiones, decisiones):
            revision.estado = Revision.Estado.COMPLETADA
            revision.decision = decision
            revision.comentarios = f"Comentario de {revision.revisor_id}"
            revision.fecha_entrega = timezone.now()
            revision.save(update_fields=["estado", "decision", "comentarios", "fecha_entrega"])

    def test_mayoria_aceptacion_en_ambas_combinaciones(self):
        """Tres, o dos, aceptaciones conducen a APROBADO."""
        for decisiones in (
            ["ACEPTADO", "ACEPTADO", "ACEPTADO"],
            ["ACEPTADO", "ACEPTADO", "RECHAZADO"],
        ):
            with self.subTest(decisiones=decisiones):
                self.articulo.estado = Articulo.Estado.EN_REVISION
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=self.articulo.estado)
                HistorialEstado.objects.filter(articulo=self.articulo).delete()
                self.completar(decisiones)

                resultado = verificar_consolidacion_veredicto(self.articulo, self.jurados[0])

                self.assertEqual(resultado["veredicto"], Articulo.Estado.APROBADO)
                self.articulo.refresh_from_db()
                self.assertEqual(self.articulo.estado, Articulo.Estado.APROBADO)

    def test_mayoria_rechazo_en_ambas_combinaciones(self):
        """Dos, o tres, rechazos conducen a RECHAZADO."""
        for decisiones in (
            ["ACEPTADO", "RECHAZADO", "RECHAZADO"],
            ["RECHAZADO", "RECHAZADO", "RECHAZADO"],
        ):
            with self.subTest(decisiones=decisiones):
                self.articulo.estado = Articulo.Estado.EN_REVISION
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=self.articulo.estado)
                HistorialEstado.objects.filter(articulo=self.articulo).delete()
                self.completar(decisiones)

                resultado = verificar_consolidacion_veredicto(self.articulo, self.jurados[0])

                self.assertEqual(resultado["veredicto"], Articulo.Estado.RECHAZADO)
                self.articulo.refresh_from_db()
                self.assertEqual(self.articulo.estado, Articulo.Estado.RECHAZADO)

    def test_no_decide_con_evaluaciones_incompletas_o_pendientes(self):
        """Solo las tres revisiones completadas activan el veredicto."""
        self.completar(["ACEPTADO", "RECHAZADO", "ACEPTADO"])
        self.revisiones[2].estado = Revision.Estado.PENDIENTE
        self.revisiones[2].decision = ""
        self.revisiones[2].fecha_entrega = None
        self.revisiones[2].save(update_fields=["estado", "decision", "fecha_entrega"])

        resultado = verificar_consolidacion_veredicto(self.articulo, self.jurados[0])

        self.assertFalse(resultado["listo_para_veredicto"])
        self.assertIsNone(resultado["veredicto"])
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.EN_REVISION)

    def test_ejecucion_repetida_no_duplica_la_traza(self):
        """Una segunda consolidación devuelve el resultado sin otra transición."""
        self.completar(["ACEPTADO", "ACEPTADO", "RECHAZADO"])

        primera = verificar_consolidacion_veredicto(self.articulo, self.jurados[0])
        segunda = verificar_consolidacion_veredicto(self.articulo, self.jurados[1])

        self.assertEqual(primera["veredicto"], segunda["veredicto"])
        self.assertEqual(HistorialEstado.objects.filter(articulo=self.articulo).count(), 1)
        traza = HistorialEstado.objects.get(articulo=self.articulo)
        self.assertEqual(
            (traza.estado_anterior, traza.estado_nuevo),
            (Articulo.Estado.EN_REVISION, Articulo.Estado.APROBADO),
        )

    def test_fallo_de_historial_revierte_el_estado(self):
        """Si falla la auditoría, la transacción conserva el estado anterior."""
        self.completar(["ACEPTADO", "RECHAZADO", "RECHAZADO"])

        with patch.object(HistorialEstado.objects, "create", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                verificar_consolidacion_veredicto(self.articulo, self.jurados[0])

        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.EN_REVISION)
        self.assertFalse(HistorialEstado.objects.filter(articulo=self.articulo).exists())

    def test_base_de_datos_rechaza_dos_asignaciones_del_mismo_jurado(self):
        """La restricción única impide que un jurado cuente dos veces."""
        with self.assertRaises(IntegrityError):
            Revision.objects.create(articulo=self.articulo, revisor=self.jurados[0])
