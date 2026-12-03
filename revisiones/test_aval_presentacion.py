"""
Pruebas unitarias del aval de presentación por jurados originales (HU-31.1c).

Cubren:
- Restricción de acceso (HTTP 403) a miembros del Comité no asignados como
  jurados en Revision y a usuarios sin rol activo COMITE.
- Prevención de duplicidad: un jurado asignado no puede avalar dos veces
  el mismo artículo (HTTP 400 y restricción única en tabla AVAL).
- Motor de mayoría 2 de 3: con 1 aval a favor no cambia de estado; con 2
  avales a favor pasa a CON AVAL PARA PRESENTACIÓN con trazabilidad en historial.
"""

from django.db import IntegrityError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Aval, Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario

ACEPTADO = Aval.Decision.ACEPTADO
RECHAZADO = Aval.Decision.RECHAZADO


class AvalPresentacionTests(APITestCase):
    """Pruebas del endpoint POST /api/articulos/{id}/aval-presentacion/ (HU-31)."""

    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor.aval@ejemplo.com", Rol.Nombre.AUTOR)
        cls.jurados = [
            crear_usuario(f"jurado.aval{n}@ejemplo.com", Rol.Nombre.COMITE)
            for n in (1, 2, 3)
        ]
        cls.tercero_comite = crear_usuario("tercero.comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.conferencia = crear_conferencia()

    def setUp(self):
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor,
            titulo="Optimización de redes neuronales",
            resumen="Resumen del artículo aprobado.",
            palabras_clave="redes, optimización",
            estado=Articulo.Estado.APROBADO,
        )
        self.revisiones = [
            Revision.objects.create(articulo=self.articulo, revisor=jurado)
            for jurado in self.jurados
        ]
        self.url = reverse("articulos:aval-presentacion", args=[self.articulo.id])

    def enviar_aval(self, usuario, decision=ACEPTADO, comentarios="Cumple observaciones."):
        self.client.force_authenticate(user=usuario)
        return self.client.post(
            self.url,
            {"decision": decision, "comentarios": comentarios},
            format="json",
        )

    
    def test_deniega_403_a_miembro_comite_no_asignado_como_jurado(self):
        respuesta = self.enviar_aval(self.tercero_comite, decision=ACEPTADO)

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Aval.objects.filter(articulo=self.articulo).exists())

    def test_deniega_403_a_usuario_sin_rol_comite(self):
        respuesta = self.enviar_aval(self.autor, decision=ACEPTADO)

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Aval.objects.filter(articulo=self.articulo).exists())

   
    def test_evita_que_un_mismo_jurado_avale_dos_veces(self):
        primera = self.enviar_aval(self.jurados[0], decision=ACEPTADO)
        segunda = self.enviar_aval(self.jurados[0], decision=ACEPTADO)

        self.assertEqual(primera.status_code, status.HTTP_201_CREATED)
        self.assertEqual(segunda.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            Aval.objects.filter(articulo=self.articulo, revisor=self.jurados[0]).count(),
            1,
        )

    def test_restriccion_unica_en_base_de_datos_impide_duplicados(self):
        Aval.objects.create(
            articulo=self.articulo, revisor=self.jurados[0], decision=ACEPTADO
        )
        with self.assertRaises(IntegrityError):
            Aval.objects.create(
                articulo=self.articulo, revisor=self.jurados[0], decision=RECHAZADO
            )


    def test_con_un_solo_aval_no_cambia_estado_del_articulo(self):
        respuesta = self.enviar_aval(self.jurados[0], decision=ACEPTADO)

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(respuesta.data["conteo"]["avales_a_favor"], 1)
        self.assertFalse(respuesta.data["conteo"]["habilitado_presentacion"])

        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.APROBADO)
        self.assertFalse(HistorialEstado.objects.filter(articulo=self.articulo).exists())

    def test_con_dos_avales_a_favor_habilita_para_presentacion(self):
        self.enviar_aval(self.jurados[0], decision=ACEPTADO)
        segunda = self.enviar_aval(self.jurados[1], decision=ACEPTADO)

        self.assertEqual(segunda.status_code, status.HTTP_201_CREATED)
        self.assertEqual(segunda.data["conteo"]["avales_a_favor"], 2)
        self.assertTrue(segunda.data["conteo"]["habilitado_presentacion"])
        self.assertEqual(
            segunda.data["conteo"]["estado_articulo"],
            Articulo.Estado.CON_AVAL_PRESENTACION,
        )

        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.CON_AVAL_PRESENTACION)

        historial = HistorialEstado.objects.filter(articulo=self.articulo).get()
        self.assertEqual(historial.estado_anterior, Articulo.Estado.APROBADO)
        self.assertEqual(historial.estado_nuevo, Articulo.Estado.CON_AVAL_PRESENTACION)
        self.assertEqual(historial.usuario, self.jurados[1])