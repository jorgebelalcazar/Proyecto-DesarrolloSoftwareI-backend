"""
Pruebas de la verificación del PIN sin gastarlo (HU-07, verificar-pin).

Endpoint: POST /api/auth/verificar-pin/

Cubren:
  - PIN válido: responde 200, no cambia la clave y NO gasta el PIN; después
    confirmar-pin funciona con el mismo PIN.
  - PIN erróneo, vencido o usado, correo inexistente y cuenta desactivada:
    el mismo 400 de confirmar-pin, sin revelar la causa.
  - Los 3 intentos se comparten con confirmar-pin: verificar no da intentos
    extra para adivinar el PIN.
  - El límite por IP también se comparte con confirmar-pin.
  - Formato inválido: 400 en el campo, sin gastar intentos.
"""

from datetime import timedelta

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from usuarios.models import CodigoRecuperacion, Usuario

from .test_confirmar_pin import CLAVE_ACTUAL, CLAVE_NUEVA, CORREO, MENSAJE_PIN_INVALIDO, PIN


class VerificarPinTests(APITestCase):
    def setUp(self):
        """Preparación común: un usuario activo con un PIN vigente."""
        self.usuario = Usuario.objects.create_user(
            CORREO, CLAVE_ACTUAL,
            nombres="Ana", apellidos="Pérez",
            afiliacion="Universidad del Valle", pais="Colombia",
        )
        self.codigo = CodigoRecuperacion(usuario=self.usuario)
        self.codigo.asignar_pin(PIN)
        self.codigo.save()
        self.url = reverse("autenticacion:verificar-pin")

    def verificar(self, pin=PIN, correo=CORREO):
        """Atajo: comprueba el PIN (paso intermedio del front)."""
        return self.client.post(self.url, {"correo": correo, "pin": pin}, format="json")

    def confirmar(self, pin=PIN):
        """Atajo: cambia la clave con el PIN (confirmar-pin)."""
        return self.client.post(
            reverse("autenticacion:confirmar-pin"),
            {"correo": CORREO, "pin": pin, "clave": CLAVE_NUEVA, "confirmacion_clave": CLAVE_NUEVA},
            format="json",
        )

    def assert_pin_rechazado(self, respuesta):
        """El mismo 400 de confirmar-pin, sin importar la causa."""
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(str(respuesta.data["detail"]), MENSAJE_PIN_INVALIDO)

    # ---------------------------------------------- PIN válido
    def test_pin_valido_responde_200_sin_gastar_el_pin(self):
        respuesta = self.verificar(correo="ANA@Correo.com")

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.codigo.refresh_from_db()
        self.assertEqual((self.codigo.usado, self.codigo.intentos), (False, 0))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password(CLAVE_ACTUAL))

    def test_despues_de_verificar_el_mismo_pin_cambia_la_clave(self):
        self.verificar()

        respuesta = self.confirmar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password(CLAVE_NUEVA))

    # ---------------------------------------------- PIN que no sirve
    def test_pin_erroneo_devuelve_400_y_suma_un_intento(self):
        respuesta = self.verificar(pin="000000")

        self.assert_pin_rechazado(respuesta)
        self.codigo.refresh_from_db()
        self.assertEqual(self.codigo.intentos, 1)

    def test_los_3_intentos_se_comparten_con_confirmar_pin(self):
        self.verificar(pin="000000")
        self.verificar(pin="111111")
        self.confirmar(pin="222222")

        # Con 3 errores entre los dos endpoints, ni el PIN correcto sirve.
        self.assert_pin_rechazado(self.verificar())
        self.assert_pin_rechazado(self.confirmar())
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password(CLAVE_ACTUAL))

    def test_pin_vencido_o_usado_es_rechazado(self):
        CodigoRecuperacion.objects.filter(pk=self.codigo.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )
        self.assert_pin_rechazado(self.verificar())

        CodigoRecuperacion.objects.filter(pk=self.codigo.pk).update(
            expira_en=timezone.now() + timedelta(minutes=10), usado=True
        )
        self.assert_pin_rechazado(self.verificar())

    def test_correo_inexistente_o_cuenta_desactivada_reciben_el_mismo_mensaje(self):
        self.assert_pin_rechazado(self.verificar(correo="nadie@correo.com"))

        Usuario.objects.filter(pk=self.usuario.pk).update(activo=False)
        self.assert_pin_rechazado(self.verificar())

    def test_formato_invalido_devuelve_400_sin_gastar_intentos(self):
        for pin in ("12345", "12a456", ""):
            with self.subTest(pin=pin):
                respuesta = self.verificar(pin=pin)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("pin", respuesta.data)
        self.codigo.refresh_from_db()
        self.assertEqual(self.codigo.intentos, 0)

    # ---------------------------------------------- Límite por IP
    @override_settings(LIMITES_DE_INTENTOS={"confirmar_pin": "2/min"})
    def test_el_limite_por_ip_se_comparte_con_confirmar_pin(self):
        cache.clear()
        self.verificar(pin="000000")
        self.confirmar(pin="111111")

        respuesta = self.verificar()

        self.assertEqual(respuesta.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        cache.clear()