"""
Pruebas unitarias y de API para el cierre automático como NO_SELECCIONADO (HU-34).

Endpoint: POST /api/revisiones/evaluar-no-seleccionados/

Cubren:
- Plazo de corrección vencido sin versión CORRECCION -> NO_SELECCIONADO + traza en historial_estado.
- Plazo de corrección vencido CON versión CORRECCION entregada -> permanece APROBADO.
- Plazo de corrección vigente sin versión CORRECCION -> permanece APROBADO.
- Plazo de versión final vencido sin versión FINAL -> NO_SELECCIONADO + traza en historial_estado.
- Plazo de versión final vencido CON versión FINAL entregada -> permanece CON_AVAL_PRESENTACION.
- 2 avales DENEGADOS en presentación o publicación -> NO_SELECCIONADO + traza en historial_estado.
- Permisos y errores HTTP: 401 sin token, 403 rol distinto a COMITE, 400 sin edición vigente o
  articulo_id inválido, 404 articulo_id inexistente.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado, VersionArticulo
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Aval, Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario


def crear_articulo_en_estado(conferencia, autor, jurados, estado=Articulo.Estado.APROBADO):
    """Crea un artículo con 3 revisiones completadas en el estado indicado."""
    articulo = Articulo.objects.create(
        conferencia=conferencia,
        linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
        autor_responsable=autor,
        titulo=f"Artículo {estado}",
        resumen="Resumen de prueba.",
        palabras_clave="ia, datos",
        estado=estado,
    )
    for jurado in jurados:
        Revision.objects.create(
            articulo=articulo,
            revisor=jurado,
            estado=Revision.Estado.COMPLETADA,
            decision=Revision.Decision.ACEPTADO,
            comentarios="Aprobado.",
            fecha_entrega=timezone.now(),
        )
    return articulo


class EvaluarNoSeleccionadosTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor.hu34@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite.hu34@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurados = [
            crear_usuario(f"jurado.hu34.{n}@ejemplo.com", Rol.Nombre.COMITE)
            for n in (1, 2, 3)
        ]
        cls.conferencia = crear_conferencia()
        cls.url = reverse("revisiones:evaluar-no-seleccionados")

    def vencer_plazo_correccion(self):
        ahora = timezone.now()
        Conferencia.objects.filter(pk=self.conferencia.pk).update(
            limite_postulacion=ahora - timedelta(days=2),
            limite_revision=ahora - timedelta(days=1),
            limite_correccion=ahora - timedelta(minutes=5),
            limite_version_final=ahora + timedelta(days=5),
        )

    def vencer_plazo_version_final(self):
        ahora = timezone.now()
        Conferencia.objects.filter(pk=self.conferencia.pk).update(
            limite_postulacion=ahora - timedelta(days=3),
            limite_revision=ahora - timedelta(days=2),
            limite_correccion=ahora - timedelta(days=1),
            limite_version_final=ahora - timedelta(minutes=5),
        )

    def ejecutar(self, usuario=None, payload=None):
        self.client.force_authenticate(user=usuario if usuario is not None else self.comite)
        return self.client.post(self.url, payload or {}, format="json")

    def test_plazo_correccion_vencido_sin_entrega_pasa_a_no_seleccionado(self):
        self.vencer_plazo_correccion()
        articulo = crear_articulo_en_estado(
            self.conferencia, self.autor, self.jurados, estado=Articulo.Estado.APROBADO
        )

        respuesta = self.ejecutar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_no_seleccionados"], 1)
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.NO_SELECCIONADO)

        fila = HistorialEstado.objects.get(articulo=articulo)
        self.assertEqual(fila.estado_anterior, Articulo.Estado.APROBADO)
        self.assertEqual(fila.estado_nuevo, Articulo.Estado.NO_SELECCIONADO)
        self.assertEqual(fila.usuario, self.comite)
        self.assertIn("plazo de corrección", fila.observacion)

    def test_plazo_correccion_vencido_con_version_entregada_no_cambia(self):
        self.vencer_plazo_correccion()
        articulo = crear_articulo_en_estado(
            self.conferencia, self.autor, self.jurados, estado=Articulo.Estado.APROBADO
        )
        VersionArticulo.objects.create(
            articulo=articulo,
            tipo=VersionArticulo.Tipo.CORRECCION,
            numero=2,
            ruta_pdf=f"articulos/{articulo.id}/corregida.pdf",
        )

        respuesta = self.ejecutar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_no_seleccionados"], 0)
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.APROBADO)
        self.assertFalse(HistorialEstado.objects.filter(articulo=articulo).exists())

    def test_plazo_correccion_vigente_sin_entrega_permanece_aprobado(self):
        articulo = crear_articulo_en_estado(
            self.conferencia, self.autor, self.jurados, estado=Articulo.Estado.APROBADO
        )

        respuesta = self.ejecutar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_no_seleccionados"], 0)
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.APROBADO)

    def test_plazo_version_final_vencido_sin_entrega_pasa_a_no_seleccionado(self):
        self.vencer_plazo_version_final()
        articulo = crear_articulo_en_estado(
            self.conferencia,
            self.autor,
            self.jurados,
            estado=Articulo.Estado.CON_AVAL_PRESENTACION,
        )

        respuesta = self.ejecutar(payload={"articulo_id": articulo.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_no_seleccionados"], 1)
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.NO_SELECCIONADO)

        fila = HistorialEstado.objects.get(articulo=articulo)
        self.assertEqual(fila.estado_anterior, Articulo.Estado.CON_AVAL_PRESENTACION)
        self.assertEqual(fila.estado_nuevo, Articulo.Estado.NO_SELECCIONADO)
        self.assertIn("plazo de versión final", fila.observacion)

    def test_plazo_version_final_vencido_con_version_final_no_cambia(self):
        self.vencer_plazo_version_final()
        articulo = crear_articulo_en_estado(
            self.conferencia,
            self.autor,
            self.jurados,
            estado=Articulo.Estado.CON_AVAL_PRESENTACION,
        )
        VersionArticulo.objects.create(
            articulo=articulo,
            tipo=VersionArticulo.Tipo.FINAL,
            numero=3,
            ruta_pdf=f"articulos/{articulo.id}/final.pdf",
            ruta_copyright=f"articulos/{articulo.id}/copyright/cesion.pdf",
            tamano_copyright_bytes=2048,
        )

        respuesta = self.ejecutar(payload={"articulo_id": articulo.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_no_seleccionados"], 0)
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.CON_AVAL_PRESENTACION)

    def test_dos_avales_denegados_en_presentacion_pasa_a_no_seleccionado(self):
        articulo = crear_articulo_en_estado(
            self.conferencia, self.autor, self.jurados, estado=Articulo.Estado.APROBADO
        )
        revisiones = list(articulo.revisiones.order_by("id"))
        for rev in revisiones[:2]:
            Aval.objects.create(
                revision=rev,
                tipo=Aval.Tipo.PRESENTACION,
                decision=Aval.Decision.DENEGADO,
                comentarios="No corrigió la metodología.",
            )

        respuesta = self.ejecutar(payload={"articulo_id": articulo.id})

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_no_seleccionados"], 1)
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.NO_SELECCIONADO)

        fila = HistorialEstado.objects.get(articulo=articulo)
        self.assertEqual(fila.estado_nuevo, Articulo.Estado.NO_SELECCIONADO)
        self.assertIn("2 de 3 jurados negaron el aval de presentación", fila.observacion)

    def test_permisos_y_validaciones_http(self):
        # 401 sin autenticación
        self.client.force_authenticate(user=None)
        self.assertEqual(
            self.client.post(self.url, {}, format="json").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        # 403 usuario con rol AUTOR
        self.assertEqual(
            self.ejecutar(usuario=self.autor).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 400 articulo_id inválido
        self.assertEqual(
            self.ejecutar(payload={"articulo_id": "abc"}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        # 404 articulo_id inexistente
        self.assertEqual(
            self.ejecutar(payload={"articulo_id": 999999}).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # 400 sin edición vigente
        Conferencia.objects.all().delete()
        self.assertEqual(
            self.ejecutar().status_code,
            status.HTTP_400_BAD_REQUEST,
        )