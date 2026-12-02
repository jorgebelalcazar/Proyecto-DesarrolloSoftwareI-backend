"""
Pruebas de la rotación del token de renovación (HU-03, SIMPLE_JWT).

Con ROTATE_REFRESH_TOKENS y BLACKLIST_AFTER_ROTATION, cada uso de
/api/auth/refresh/ entrega un refresh NUEVO y deja el usado en la lista
negra. Así un refresh robado sirve una sola vez.
"""

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from usuarios.models import Usuario

from .tokens import revocar_sesiones


class RotacionDelRefreshTests(APITestCase):
    def setUp(self):
        self.ana = Usuario.objects.create_user(
            "ana@correo.com", "ClaveSegura123",
            nombres="Ana", apellidos="Pérez", afiliacion="Univalle", pais="Colombia",
        )
        self.refresh = str(RefreshToken.for_user(self.ana))

    def renovar(self, refresh):
        return self.client.post(reverse("autenticacion:refresh"), {"refresh": refresh}, format="json")

    def test_renovar_entrega_un_access_y_un_refresh_nuevos(self):
        respuesta = self.renovar(self.refresh)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertIn("access", respuesta.data)
        self.assertNotEqual(respuesta.data["refresh"], self.refresh)

    def test_el_refresh_usado_ya_no_sirve(self):
        self.renovar(self.refresh)

        respuesta = self.renovar(self.refresh)

        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_el_refresh_nuevo_sirve_y_tambien_rota(self):
        nuevo = self.renovar(self.refresh).data["refresh"]

        respuesta = self.renovar(nuevo)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertNotEqual(respuesta.data["refresh"], nuevo)

    def test_el_refresh_rotado_queda_registrado_y_se_puede_revocar(self):
        """Integración con la HU-07 y la HU-12: revocar_sesiones también lo cierra."""
        nuevo = self.renovar(self.refresh).data["refresh"]
        jti = RefreshToken(nuevo)["jti"]
        self.assertTrue(OutstandingToken.objects.filter(jti=jti, user=self.ana).exists())

        revocar_sesiones(self.ana)

        self.assertEqual(self.renovar(nuevo).status_code, status.HTTP_401_UNAUTHORIZED)