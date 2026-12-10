"""
Pruebas del cierre de sesiones al cambiar la clave (HU-07).

Cuando el usuario recupera su clave con el PIN, todas las sesiones que
estaban abiertas con la clave anterior deben dejar de servir:
  - el token de renovación (refresh) queda en la lista negra: 401 en
    /api/auth/refresh/;
  - el token de acceso deja de servir de inmediato: 401 en cualquier
    endpoint protegido (CHECK_REVOKE_TOKEN).
Y lo que NO debe pasar: cerrar sesiones si el PIN falla, o tocar las
sesiones de otros usuarios.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from usuarios.models import CodigoRecuperacion, Usuario

from .tokens import revocar_sesiones

CLAVE_ACTUAL = "ClaveSegura123"
CLAVE_NUEVA = "NuevaClave456"
PIN = "123456"


def crear_usuario(correo):
    return Usuario.objects.create_user(
        correo, CLAVE_ACTUAL,
        nombres="Ana", apellidos="Pérez",
        afiliacion="Universidad del Valle", pais="Colombia",
    )


class CerrarSesionesAlRecuperarClaveTests(APITestCase):
    def setUp(self):
        """Ana tiene dos sesiones abiertas (computador y celular) y un PIN vigente."""
        self.ana = crear_usuario("ana@correo.com")
        self.computador = RefreshToken.for_user(self.ana)
        self.celular = RefreshToken.for_user(self.ana)
        codigo = CodigoRecuperacion(usuario=self.ana)
        codigo.asignar_pin(PIN)
        codigo.save()

    # ------------------------------------------------------------- Ayudas
    def confirmar_pin(self, pin=PIN):
        return self.client.post(
            reverse("autenticacion:confirmar-pin"),
            {"correo": "ana@correo.com", "pin": pin, "clave": CLAVE_NUEVA, "confirmacion_clave": CLAVE_NUEVA},
            format="json",
        )

    def renovar(self, refresh):
        return self.client.post(reverse("autenticacion:refresh"), {"refresh": str(refresh)}, format="json")

    def consultar_sesion(self, access):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        respuesta = self.client.get(reverse("autenticacion:sesion"))
        self.client.credentials()
        return respuesta

    # ------------------------------------------- Al cambiar la clave
    def test_los_refresh_anteriores_quedan_en_la_lista_negra(self):
        self.assertEqual(self.confirmar_pin().status_code, status.HTTP_200_OK)

        for nombre, refresh in (("computador", self.computador), ("celular", self.celular)):
            with self.subTest(sesion=nombre):
                self.assertEqual(self.renovar(refresh).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_los_access_anteriores_dejan_de_servir_de_inmediato(self):
        access = str(self.computador.access_token)
        self.assertEqual(self.consultar_sesion(access).status_code, status.HTTP_200_OK)

        self.confirmar_pin()

        self.assertEqual(self.consultar_sesion(access).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_una_sesion_nueva_con_la_clave_nueva_si_funciona(self):
        self.confirmar_pin()

        nueva = RefreshToken.for_user(Usuario.objects.get(pk=self.ana.pk))

        self.assertEqual(self.consultar_sesion(str(nueva.access_token)).status_code, status.HTTP_200_OK)
        self.assertEqual(self.renovar(nueva).status_code, status.HTTP_200_OK)

    # -------------------------------------------- Lo que NO debe pasar
    def test_un_pin_erroneo_no_cierra_las_sesiones(self):
        self.confirmar_pin(pin="000000")

        # Primero la lista negra: al renovar, la rotación (HU-03) sí pone en
        # ella el refresh usado, y eso no tiene que ver con el PIN.
        self.assertFalse(BlacklistedToken.objects.exists())
        self.assertEqual(self.renovar(self.computador).status_code, status.HTTP_200_OK)

    def test_no_toca_las_sesiones_de_otro_usuario(self):
        luis = crear_usuario("luis@correo.com")
        sesion_luis = RefreshToken.for_user(luis)

        self.confirmar_pin()

        self.assertEqual(self.renovar(sesion_luis).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.consultar_sesion(str(sesion_luis.access_token)).status_code, status.HTTP_200_OK
        )


class CambioDeClavePorOtroCaminoTests(APITestCase):
    def test_cualquier_cambio_de_clave_invalida_los_access(self):
        """CHECK_REVOKE_TOKEN: también aplica a changepassword o al panel de administración."""
        ana = crear_usuario("ana@correo.com")
        access = str(RefreshToken.for_user(ana).access_token)

        ana.set_password(CLAVE_NUEVA)
        ana.save()

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        respuesta = self.client.get(reverse("autenticacion:sesion"))
        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)


class RevocarSesionesTests(APITestCase):
    def test_revoca_solo_las_vigentes_y_devuelve_cuantas(self):
        ana = crear_usuario("ana@correo.com")
        RefreshToken.for_user(ana)
        RefreshToken.for_user(ana)
        cerrada = RefreshToken.for_user(ana)
        cerrada.blacklist()  # ya cerrada con logout (HU-05)
        vencida = RefreshToken.for_user(ana)
        OutstandingToken.objects.filter(jti=vencida["jti"]).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )

        self.assertEqual(revocar_sesiones(ana), 2)
        self.assertEqual(BlacklistedToken.objects.count(), 3)
        # Llamarla otra vez no repite nada.
        self.assertEqual(revocar_sesiones(ana), 0)