"""Pruebas de visibilidad de la retroalimentación de la HU-29."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo
from conferencias.models import Conferencia
from core.models import LineaTematica
from revisiones.models import Revision
from usuarios.models import Rol
from revisiones.test_asignacion_automatica import crear_usuario


class RetroalimentacionArticuloTests(APITestCase):
    """Comprueba visibilidad de comentarios desde el detalle autorizado."""

    @classmethod
    def setUpTestData(cls):
        """Crea autores, jurados, Comité y el artículo con tres evaluaciones."""
        cls.autor = crear_usuario("autor-retro@ejemplo.com", Rol.Nombre.AUTOR)
        cls.otro_autor = crear_usuario("otro-retro@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite-retro@ejemplo.com", Rol.Nombre.COMITE)
        cls.jurados = [
            crear_usuario(f"j{i}-retro@ejemplo.com", Rol.Nombre.COMITE)
            for i in range(1, 4)
        ]
        ahora = timezone.now()
        hoy = timezone.localdate()
        conferencia = Conferencia.objects.create(
            nombre="Nexo retroalimentación",
            limite_postulacion=ahora + timedelta(days=10),
            limite_revision=ahora + timedelta(days=20),
            limite_correccion=ahora + timedelta(days=30),
            limite_version_final=ahora + timedelta(days=40),
            fecha_inicio_evento=hoy + timedelta(days=50),
            fecha_fin_evento=hoy + timedelta(days=52),
        )
        cls.articulo = Articulo.objects.create(
            conferencia=conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=cls.autor,
            titulo="Retroalimentación privada",
            resumen="Resumen.",
            palabras_clave="revisión",
            estado=Articulo.Estado.APROBADO,
        )
        for jurado in cls.jurados:
            Revision.objects.create(
                articulo=cls.articulo,
                revisor=jurado,
                estado=Revision.Estado.COMPLETADA,
                decision=Revision.Decision.ACEPTADO,
                comentarios=f"Comentario privado de {jurado.nombres}.",
                fecha_entrega=timezone.now(),
            )

    def consultar_como(self, usuario, rol):
        """Consulta el detalle con el rol activo pedido."""
        self.client.force_authenticate(user=usuario)
        return self.client.get(
            reverse("articulos:detalle", args=[self.articulo.pk]),
            HTTP_X_ROL_ACTIVO=rol,
        )

    def test_autor_ve_sus_comentarios_y_comite_ve_el_consolidado(self):
        """El autor dueño y el Comité reciben veredicto y comentarios."""
        autor = self.consultar_como(self.autor, "AUTOR")
        comite = self.consultar_como(self.comite, "COMITE")

        for respuesta in (autor, comite):
            self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
            self.assertEqual(respuesta.data["retroalimentacion"]["veredicto"], "APROBADO")
            self.assertEqual(len(respuesta.data["retroalimentacion"]["evaluaciones"]), 3)
            self.assertIn(
                "Comentario privado",
                respuesta.data["retroalimentacion"]["evaluaciones"][0]["comentarios"],
            )

    def test_otro_autor_no_ve_las_evaluaciones(self):
        """Un autor ajeno recibe la denegación ya aplicada al detalle."""
        respuesta = self.consultar_como(self.otro_autor, "AUTOR")

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_no_muestra_comentarios_antes_de_un_veredicto(self):
        """Las evaluaciones no se exponen mientras el artículo sigue en revisión."""
        Articulo.objects.filter(pk=self.articulo.pk).update(estado=Articulo.Estado.EN_REVISION)

        respuesta = self.consultar_como(self.autor, "AUTOR")

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIsNone(respuesta.data["retroalimentacion"])
