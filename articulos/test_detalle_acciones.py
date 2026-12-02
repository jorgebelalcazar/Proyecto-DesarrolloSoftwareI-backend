"""
Pruebas de las acciones y el estado de habilitación en la ficha (HU-19).

Endpoint: GET /api/articulos/{id}/

La ficha dice qué botones puede mostrar el front-end para QUIEN consulta:
  - puede_editar / motivo_no_editable: editar metadatos (HU-20), coautores
    (HU-15) y subir versiones del PDF (HU-23);
  - puede_deshabilitar: retirar el artículo (HU-21);
y además habilitado, motivo_deshabilitacion y fecha_deshabilitacion.

La prueba clave es la de consistencia: si la ficha dice que no se puede
editar, el PATCH responde 400 con el MISMO motivo.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Articulo
from .test_detalle_articulo import crear_conferencia, crear_usuario

SOLO_EL_AUTOR = "Solo el autor responsable puede modificar el artículo."


class AccionesDeLaFichaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR, nombres="Carlos")
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        # Autor de su artículo y, a la vez, miembro del Comité.
        cls.doble = crear_usuario("doble@ejemplo.com", Rol.Nombre.AUTOR, Rol.Nombre.COMITE)

    def setUp(self):
        self.conferencia = crear_conferencia()  # postulación abierta
        self.articulo = self.crear_articulo(self.autor)

    # ------------------------------------------------------------- Ayudas
    def crear_articulo(self, autor):
        return Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=autor, titulo="Arquitecturas limpias",
            resumen="Resumen.", palabras_clave="arquitectura",
        )

    def ficha(self, usuario, rol=None, articulo=None):
        self.client.force_authenticate(user=usuario)
        extra = {"HTTP_X_ROL_ACTIVO": rol} if rol else {}
        respuesta = self.client.get(reverse("articulos:detalle", args=[(articulo or self.articulo).pk]), **extra)
        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        return respuesta.data

    def cerrar_postulacion(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(
            limite_postulacion=timezone.now() - timedelta(minutes=1)
        )

    # ----------------------------------------------------- El autor
    def test_el_autor_con_el_plazo_abierto_puede_editar(self):
        datos = self.ficha(self.autor)

        self.assertEqual(
            datos["acciones"],
            {"puede_editar": True, "motivo_no_editable": None, "puede_deshabilitar": False},
        )
        self.assertEqual(
            (datos["habilitado"], datos["motivo_deshabilitacion"], datos["fecha_deshabilitacion"]),
            (True, "", None),
        )

    def test_con_el_plazo_vencido_no_puede_y_dice_por_que(self):
        self.cerrar_postulacion()

        acciones = self.ficha(self.autor)["acciones"]

        self.assertFalse(acciones["puede_editar"])
        self.assertIn("venció", acciones["motivo_no_editable"])

    def test_deshabilitado_muestra_el_motivo_y_bloquea_la_edicion(self):
        self.articulo.deshabilitar(self.comite, "No cumple la plantilla oficial del evento.")

        datos = self.ficha(self.autor)

        self.assertFalse(datos["habilitado"])
        self.assertEqual(datos["motivo_deshabilitacion"], "No cumple la plantilla oficial del evento.")
        self.assertIsNotNone(datos["fecha_deshabilitacion"])
        self.assertFalse(datos["acciones"]["puede_editar"])
        self.assertIn("deshabilitado", datos["acciones"]["motivo_no_editable"])

    # ------------------------------------------- Comité y Administrador
    def test_el_comite_puede_deshabilitar_pero_no_editar(self):
        self.assertEqual(
            self.ficha(self.comite)["acciones"],
            {"puede_editar": False, "motivo_no_editable": SOLO_EL_AUTOR, "puede_deshabilitar": True},
        )

    def test_ya_deshabilitado_el_comite_no_puede_deshabilitarlo_otra_vez(self):
        self.articulo.deshabilitar(self.comite, "No cumple la plantilla oficial del evento.")

        self.assertFalse(self.ficha(self.comite)["acciones"]["puede_deshabilitar"])

    def test_el_administrador_no_edita_ni_deshabilita(self):
        acciones = self.ficha(self.admin)["acciones"]

        self.assertFalse(acciones["puede_editar"])
        self.assertFalse(acciones["puede_deshabilitar"])

    # ------------------------------------------------ Cuenta el rol activo
    def test_con_dos_roles_decide_el_rol_activo(self):
        propio = self.crear_articulo(self.doble)

        como_autor = self.ficha(self.doble, "AUTOR", propio)["acciones"]
        como_comite = self.ficha(self.doble, "COMITE", propio)["acciones"]

        self.assertEqual((como_autor["puede_editar"], como_autor["puede_deshabilitar"]), (True, False))
        self.assertEqual((como_comite["puede_editar"], como_comite["puede_deshabilitar"]), (False, True))

    # ------------------------------------------ Consistencia con el back
    def test_si_la_ficha_dice_que_no_el_patch_responde_lo_mismo(self):
        self.cerrar_postulacion()
        motivo = self.ficha(self.autor)["acciones"]["motivo_no_editable"]

        respuesta = self.client.patch(
            reverse("articulos:detalle", args=[self.articulo.pk]), {"titulo": "Nuevo"}, format="json"
        )

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(respuesta.data["detail"], motivo)