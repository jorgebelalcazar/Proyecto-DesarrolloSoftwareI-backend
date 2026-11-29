"""
Pruebas de la bandeja del jurado (HU-27).

Endpoints:
  - GET /api/revisiones/mis-asignaciones/   (bandeja)
  - GET /api/revisiones/{id}/               (una revisión, con la rúbrica)

Cubren el caso de prueba CP-23 de la subtarea de QA HU-27.3a:
  - dos jurados ven cada uno solo sus asignaciones, sin cruce de información;
    la revisión de otro jurado responde 404 (no se revela que exista).
Y además: datos de cada fila, PDF vigente con enlace firmado, una sola firma
para toda la página, Supabase caído, filtros por estado, orden, artículos
deshabilitados, plazo de revisión, permisos y el detalle con la rúbrica.

Las pruebas NO se conectan con Supabase: la firma de enlaces se reemplaza
con unittest.mock.patch.
"""

from datetime import timedelta
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, VersionArticulo
from conferencias.models import CriterioEvaluacion
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Calificacion, Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario

URL = reverse("revisiones:mis-asignaciones")


def urls_falsas(rutas):
    """Reemplazo de crear_urls_firmadas_pdf: un enlace distinto por ruta."""
    return {ruta: f"https://supabase.test/{ruta}?token=x" for ruta in rutas}


@patch("revisiones.views.crear_url_firmada_pdf", side_effect=lambda ruta: f"https://supabase.test/{ruta}?token=x")
@patch("revisiones.views.crear_urls_firmadas_pdf", side_effect=urls_falsas)
class BandejaJuradoTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.si = LineaTematica.objects.get(nombre="Sistemas Inteligentes")
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurado_1 = crear_usuario("jurado1@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurado_2 = crear_usuario("jurado2@ejemplo.com", Rol.Nombre.COMITE)
        cls.conferencia = crear_conferencia()  # postulación cerrada, revisión abierta
        cls.originalidad = CriterioEvaluacion.objects.create(
            conferencia=cls.conferencia, nombre="Originalidad", puntaje_maximo=20
        )
        cls.metodologia = CriterioEvaluacion.objects.create(
            conferencia=cls.conferencia, nombre="Metodología", puntaje_maximo=30
        )

    def setUp(self):
        self.client.force_authenticate(user=self.jurado_1)

    # ------------------------------------------------------------- Ayudas
    def crear_articulo(self, titulo="Artículo", versiones=1):
        articulo = Articulo.objects.create(
            conferencia=self.conferencia, linea_tematica=self.si,
            autor_responsable=self.autor, titulo=titulo,
            resumen="Resumen del trabajo.", palabras_clave="IA, agro",
            estado=Articulo.Estado.EN_REVISION,
        )
        for numero in range(1, versiones + 1):
            VersionArticulo.objects.create(
                articulo=articulo, tipo=VersionArticulo.Tipo.INICIAL, numero=numero,
                ruta_pdf=f"articulos/{articulo.id}/v{numero}.pdf",
            )
        return articulo

    def asignar(self, articulo, jurado=None, **datos):
        return Revision.objects.create(articulo=articulo, revisor=jurado or self.jurado_1, **datos)

    def completada(self):
        return {
            "estado": Revision.Estado.COMPLETADA, "decision": Revision.Decision.ACEPTADO,
            "comentarios": "Buen trabajo.", "fecha_entrega": timezone.now(),
        }

    def bandeja(self, **params):
        return self.client.get(URL, params)

    # ------------------------------------- CP-23: aislamiento entre jurados
    def test_cp23_cada_jurado_ve_solo_sus_asignaciones(self, firmar, firmar_uno):
        mia = self.asignar(self.crear_articulo("Mío"))
        ajena = self.asignar(self.crear_articulo("Ajeno"), self.jurado_2)

        respuesta = self.bandeja()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual([r["id"] for r in respuesta.data["results"]], [mia.id])
        self.client.force_authenticate(user=self.jurado_2)
        self.assertEqual([r["id"] for r in self.bandeja().data["results"]], [ajena.id])

    def test_cp23_la_revision_de_otro_jurado_responde_404(self, firmar, firmar_uno):
        ajena = self.asignar(self.crear_articulo(), self.jurado_2)

        respuesta = self.client.get(reverse("revisiones:detalle", args=[ajena.id]))

        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)

    # ----------------------------------------- Datos de la fila (criterio 2)
    def test_fila_trae_los_datos_de_la_asignacion(self, firmar, firmar_uno):
        revision = self.asignar(self.crear_articulo("Redes neuronales"))

        fila = self.bandeja().data["results"][0]

        self.assertEqual(fila["articulo_id"], revision.articulo_id)
        self.assertEqual(fila["titulo"], "Redes neuronales")
        self.assertEqual(fila["linea_tematica"], {"id": self.si.id, "nombre": "Sistemas Inteligentes"})
        self.assertEqual(fila["estado_revision"], "PENDIENTE")
        self.assertEqual(fila["estado_revision_display"], "Pendiente")
        self.assertTrue(fila["puede_evaluar"])
        self.assertEqual(
            fila["fecha_limite"],
            timezone.localtime(self.conferencia.limite_revision).isoformat(),
        )

    def test_la_fila_no_revela_al_autor(self, firmar, firmar_uno):
        self.asignar(self.crear_articulo())

        fila = self.bandeja().data["results"][0]

        self.assertFalse({"autor", "autor_responsable", "coautores"} & set(fila))

    def test_entrega_el_pdf_vigente_con_su_enlace(self, firmar, firmar_uno):
        revision = self.asignar(self.crear_articulo(versiones=3))

        fila = self.bandeja().data["results"][0]

        self.assertEqual(fila["version_pdf"], 3)
        self.assertIn(f"articulos/{revision.articulo_id}/v3.pdf", fila["url_pdf"])
        self.assertEqual(fila["vence_en_segundos"], 900)

    def test_articulo_sin_pdf_sale_sin_enlace(self, firmar, firmar_uno):
        self.asignar(self.crear_articulo(versiones=0))

        fila = self.bandeja().data["results"][0]

        self.assertIsNone(fila["version_pdf"])
        self.assertIsNone(fila["url_pdf"])

    # --------------------------------------------- Rendimiento (criterio 3)
    def test_firma_todos_los_pdf_de_la_pagina_en_una_llamada(self, firmar, firmar_uno):
        for n in range(3):
            self.asignar(self.crear_articulo(f"A{n}"))

        self.bandeja()

        firmar.assert_called_once()
        self.assertEqual(len(firmar.call_args.args[0]), 3)
        firmar_uno.assert_not_called()

    def test_si_supabase_falla_la_bandeja_sale_sin_enlaces(self, firmar, firmar_uno):
        self.asignar(self.crear_articulo())
        firmar.side_effect = OSError("sin conexión")

        with self.assertLogs("revisiones.views", level="ERROR"):
            respuesta = self.bandeja()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["results"][0]["url_pdf"])
    # ------------------------------------------------- Filtros y orden
    def test_filtra_por_estado_de_la_revision(self, firmar, firmar_uno):
        pendiente = self.asignar(self.crear_articulo("P"))
        completada = self.asignar(self.crear_articulo("C"), **self.completada())

        for estado, esperada in (("PENDIENTE", pendiente), ("COMPLETADA", completada)):
            with self.subTest(estado=estado):
                ids = [r["id"] for r in self.bandeja(estado=estado).data["results"]]
                self.assertEqual(ids, [esperada.id])

    def test_estado_invalido_devuelve_400(self, firmar, firmar_uno):
        respuesta = self.bandeja(estado="EVALUADO")
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pendientes_primero_y_luego_las_mas_recientes(self, firmar, firmar_uno):
        completada = self.asignar(self.crear_articulo("C"), **self.completada())
        vieja = self.asignar(self.crear_articulo("Vieja"))
        nueva = self.asignar(self.crear_articulo("Nueva"))

        ids = [r["id"] for r in self.bandeja().data["results"]]

        self.assertEqual(ids, [nueva.id, vieja.id, completada.id])

    def test_completada_muestra_su_decision_y_ya_no_se_puede_evaluar(self, firmar, firmar_uno):
        self.asignar(self.crear_articulo(), **self.completada())

        fila = self.bandeja().data["results"][0]

        self.assertEqual(fila["decision"], "ACEPTADO")
        self.assertIsNotNone(fila["fecha_entrega"])
        self.assertFalse(fila["puede_evaluar"])

    def test_vencido_el_plazo_de_revision_no_se_puede_evaluar(self, firmar, firmar_uno):
        self.asignar(self.crear_articulo())
        self.conferencia.limite_revision = timezone.now() - timedelta(minutes=1)
        self.conferencia.save()

        self.assertFalse(self.bandeja().data["results"][0]["puede_evaluar"])

    def test_no_muestra_articulos_deshabilitados(self, firmar, firmar_uno):
        articulo = self.crear_articulo()
        self.asignar(articulo)
        articulo.deshabilitar(self.jurado_2, "Fuera del alcance temático del evento.")

        self.assertEqual(self.bandeja().data["count"], 0)

    # ------------------------------------------------------------ Permisos
    def test_sin_autenticar_responde_401(self, firmar, firmar_uno):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.bandeja().status_code, status.HTTP_401_UNAUTHORIZED)

    def test_autor_responde_403(self, firmar, firmar_uno):
        self.client.force_authenticate(user=self.autor)
        self.assertEqual(self.bandeja().status_code, status.HTTP_403_FORBIDDEN)

    def test_comite_con_rol_activo_autor_responde_403(self, firmar, firmar_uno):
        self.jurado_1.asignar_rol(Rol.Nombre.AUTOR)

        respuesta = self.client.get(URL, HTTP_X_ROL_ACTIVO="AUTOR")

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    # ------------------------------------------ Detalle de una revisión
    def test_detalle_trae_resumen_y_rubrica_en_orden(self, firmar, firmar_uno):
        revision = self.asignar(self.crear_articulo(versiones=2))

        respuesta = self.client.get(reverse("revisiones:detalle", args=[revision.id]))

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"], "Resumen del trabajo.")
        self.assertEqual(
            [(c["nombre"], c["puntaje_maximo"]) for c in respuesta.data["rubrica"]],
            [("Originalidad", 20), ("Metodología", 30)],
        )
        self.assertEqual(respuesta.data["calificaciones"], [])
        self.assertIn("/v2.pdf", respuesta.data["url_pdf"])
        firmar_uno.assert_called_once()

    def test_detalle_de_una_completada_trae_lo_entregado(self, firmar, firmar_uno):
        revision = self.asignar(self.crear_articulo(), **self.completada())
        Calificacion.objects.create(revision=revision, criterio=self.originalidad, puntaje=18)

        datos = self.client.get(reverse("revisiones:detalle", args=[revision.id])).data

        self.assertEqual(datos["comentarios"], "Buen trabajo.")
        self.assertEqual(datos["calificaciones"], [{"criterio": self.originalidad.id, "puntaje": 18}])

    def test_detalle_si_supabase_falla_sale_sin_enlace(self, firmar, firmar_uno):
        revision = self.asignar(self.crear_articulo())
        firmar_uno.side_effect = OSError("sin conexión")

        with self.assertLogs("revisiones.views", level="ERROR"):
            respuesta = self.client.get(reverse("revisiones:detalle", args=[revision.id]))

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["url_pdf"])