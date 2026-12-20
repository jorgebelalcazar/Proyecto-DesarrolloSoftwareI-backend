"""
Pruebas del dashboard del Autor (HU-43.1b).

Endpoint: GET /api/dashboard/autor/

Cubren:
- CP-40a: aislamiento estricto de datos entre distintas cuentas de Autor.
- CP-40b: exactitud del cálculo de la próxima fecha límite activa.
- Autenticación: petición sin token JWT devuelve 401.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from agenda.test_editar_agenda import crear_articulo
from agenda.test_salas import crear_conferencia, crear_usuario
from articulos.models import Articulo
from core.models import LineaTematica
from usuarios.models import Rol


class DashboardAutorTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor_a = crear_usuario("autor_a.hu43@ejemplo.com", Rol.Nombre.AUTOR)
        cls.autor_b = crear_usuario("autor_b.hu43@ejemplo.com", Rol.Nombre.AUTOR)
        cls.vigente = crear_conferencia(90)
        linea = LineaTematica.objects.order_by("id").first()

       # Ajustar hitos en orden cronológico para cumplir el CHECK constraint
        ahora = timezone.now()
        cls.vigente.limite_postulacion = ahora - timedelta(days=5)
        cls.vigente.limite_revision = ahora - timedelta(days=1)
        cls.vigente.limite_correccion = ahora + timedelta(days=3, hours=2)
        cls.vigente.limite_version_final = ahora + timedelta(days=15)
        cls.vigente.save(
            update_fields=[
                "limite_postulacion",
                "limite_revision",
                "limite_correccion",
                "limite_version_final",
            ]
        )

        # Artículos de Autor A
        art_a1 = crear_articulo(cls.vigente, linea, cls.autor_a, "A1")
        art_a2 = crear_articulo(cls.vigente, linea, cls.autor_a, "A2")
        Articulo.objects.filter(pk=art_a1.pk).update(estado=Articulo.Estado.POSTULADO)
        Articulo.objects.filter(pk=art_a2.pk).update(
            estado=Articulo.Estado.CON_AVAL_PRESENTACION
        )

        # Artículos de Autor B (NO deben aparecer en el dashboard de Autor A)
        art_b1 = crear_articulo(cls.vigente, linea, cls.autor_b, "B1")
        art_b2 = crear_articulo(cls.vigente, linea, cls.autor_b, "B2")
        Articulo.objects.filter(pk=art_b1.pk).update(estado=Articulo.Estado.APROBADO)
        Articulo.objects.filter(pk=art_b2.pk).update(
            estado=Articulo.Estado.CON_AVAL_PUBLICACION
        )

    def setUp(self):
        self.url = reverse("dashboard:autor")  # ajusta el name si lo registraste distinto

    def test_requiere_autenticacion(self):
        respuesta = self.client.get(self.url)
        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_aislamiento_datos_entre_autores_y_avales(self):
        self.client.force_authenticate(user=self.autor_a)
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["total_articulos"], 2)
        self.assertEqual(respuesta.data["por_estado"]["POSTULADO"], 1)
        self.assertEqual(respuesta.data["por_estado"]["CON_AVAL_PRESENTACION"], 1)
        self.assertEqual(respuesta.data["por_estado"]["APROBADO"], 0)
        self.assertEqual(respuesta.data["por_estado"]["CON_AVAL_PUBLICACION"], 0)
        self.assertEqual(respuesta.data["avales"]["con_aval_presentacion"], 1)
        self.assertEqual(respuesta.data["avales"]["con_aval_publicacion"], 0)

    def test_proxima_fecha_limite_activa(self):
        self.client.force_authenticate(user=self.autor_a)
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        proxima = respuesta.data["proxima_fecha_limite"]
        self.assertIsNotNone(proxima)
        self.assertEqual(proxima["tipo"], "CORRECCION")
        self.assertGreaterEqual(proxima["dias_restantes"], 2)