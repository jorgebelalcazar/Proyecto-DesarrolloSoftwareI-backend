"""
Pruebas del endpoint de registro de autores.

Casos de prueba de la guía del Sprint 1:
  - CP-01.A: registro exitoso de un autor, con respuesta HTTP 201.
  - CP-01.B: rechazo por correo duplicado.

Además se prueban las reglas de la clave, la autorización de datos, la
protección contra la asignación de roles por parte del cliente y el
reCAPTCHA del registro (historia del Sprint 2 vinculada a la HU-01).

APITestCase incluye "self.client", un cliente HTTP de prueba que envía
peticiones a la API sin levantar el servidor.

El CAPTCHA se simula con @patch, igual que en el login (HU-03): las pruebas
no dependen de Google ni de internet.
"""

from unittest.mock import patch

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from autenticacion.captcha import CaptchaNoDisponible

from .models import Rol, Usuario

# Dónde se reemplaza la verificación con Google en todas estas pruebas.
CAPTCHA = "autenticacion.serializers.verificar_captcha"


def datos_validos(**cambios):
    """
    Devuelve un registro válido. Con "cambios" se modifica algún campo.

    Ejemplo: datos_validos(clave="debil") devuelve los mismos datos, pero
    con una clave distinta.
    """
    datos = {
        "correo": "maria.gomez@ejemplo.com",
        "nombres": "María",
        "apellidos": "Gómez",
        "afiliacion": "Universidad del Valle",
        "pais": "Colombia",
        "clave": "ClaveSegura123",
        "confirmacion_clave": "ClaveSegura123",
        "acepta_tratamiento_datos": True,
        "captcha": "token-captcha",
    }
    datos.update(cambios)
    return datos


# El @patch sobre la clase se aplica a TODAS sus pruebas: Google "responde"
# que el CAPTCHA es válido, y el simulador llega como parámetro.
@patch(CAPTCHA, return_value=True)
class RegistroAutorTests(APITestCase):
    def setUp(self):
        # reverse construye la dirección a partir del nombre de la ruta:
        # "usuarios:registro-autor" -> "/api/usuarios/registro-autor/"
        self.url = reverse("usuarios:registro-autor")

    def test_registro_exitoso_devuelve_201_y_crea_autor(self, captcha_falso):
        """CP-01.A: registro exitoso de un autor."""
        # Ejecutar: enviar el formulario con datos válidos (correo con mayúsculas).
        respuesta = self.client.post(
            self.url, datos_validos(correo="Maria.Gomez@Ejemplo.com"), format="json"
        )

        # Verificar: la API responde 201 Created.
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

        # Verificar: la respuesta incluye el rol AUTOR y nunca la clave.
        self.assertEqual(respuesta.data["roles"], ["AUTOR"])
        self.assertNotIn("clave", respuesta.data)
        self.assertNotIn("confirmacion_clave", respuesta.data)

        # Verificar: el usuario quedó guardado con el correo en minúsculas
        # y la clave como hash.
        usuario = Usuario.objects.get(correo="maria.gomez@ejemplo.com")
        self.assertTrue(usuario.check_password("ClaveSegura123"))
        self.assertTrue(usuario.tiene_rol(Rol.Nombre.AUTOR))

    def test_correo_duplicado_devuelve_400(self, captcha_falso):
        """CP-01.B: rechazo por correo duplicado."""
        # Preparar: ya existe una cuenta con este correo.
        self.client.post(self.url, datos_validos(), format="json")

        # Ejecutar: registrar el mismo correo con otras mayúsculas.
        respuesta = self.client.post(
            self.url, datos_validos(correo="MARIA.GOMEZ@ejemplo.com"), format="json"
        )

        # Verificar: 400, error en el campo correo y un solo usuario en la base de datos.
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("correo", respuesta.data)
        self.assertEqual(Usuario.objects.count(), 1)

    def test_claves_distintas_devuelve_400(self, captcha_falso):
        respuesta = self.client.post(
            self.url, datos_validos(confirmacion_clave="OtraClave123"), format="json"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("confirmacion_clave", respuesta.data)

    def test_clave_debil_devuelve_400(self, captcha_falso):
        # subTest ejecuta el mismo caso con varios valores y reporta cada uno por separado.
        claves_debiles = {
            "muy corta": "Corta1A",
            "sin mayúscula": "clavesegura123",
            "sin número": "ClaveSeguraSinNumero",
        }
        for motivo, clave in claves_debiles.items():
            with self.subTest(motivo=motivo):
                respuesta = self.client.post(
                    self.url,
                    datos_validos(clave=clave, confirmacion_clave=clave),
                    format="json",
                )
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("clave", respuesta.data)
    def test_sin_aceptar_tratamiento_de_datos_devuelve_400(self, captcha_falso):
        # Caso 1: la persona responde que NO acepta.
        respuesta = self.client.post(
            self.url, datos_validos(acepta_tratamiento_datos=False), format="json"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

        # Caso 2: el campo no se envía.
        datos = datos_validos()
        del datos["acepta_tratamiento_datos"]
        respuesta = self.client.post(self.url, datos, format="json")
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    def test_no_permite_asignarse_roles_ni_volverse_superusuario(self, captcha_falso):
        """Seguridad: el cliente no puede elegir sus roles ni sus privilegios."""
        # Ejecutar: intentar registrarse como administrador y superusuario.
        respuesta = self.client.post(
            self.url,
            datos_validos(roles=["ADMIN"], is_superuser=True),
            format="json",
        )

        # Verificar: el registro funciona, pero esos campos se ignoraron.
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        usuario = Usuario.objects.get(correo="maria.gomez@ejemplo.com")
        self.assertFalse(usuario.is_superuser)
        self.assertFalse(usuario.tiene_rol(Rol.Nombre.ADMIN))
        self.assertEqual(list(usuario.roles.values_list("nombre", flat=True)), ["AUTOR"])

    def test_faltan_campos_obligatorios_devuelve_400(self, captcha_falso):
        # Ejecutar: enviar un formulario vacío, solo con el CAPTCHA resuelto.
        respuesta = self.client.post(self.url, {"captcha": "token-captcha"}, format="json")

        # Verificar: la API informa cada campo obligatorio que falta.
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        for campo in ["correo", "nombres", "apellidos", "afiliacion", "pais", "clave"]:
            self.assertIn(campo, respuesta.data)


# ===========================================================================
# reCAPTCHA EN EL REGISTRO (historia del Sprint 2 vinculada a la HU-01)
# ===========================================================================
class CaptchaRegistroTests(APITestCase):
    def setUp(self):
        self.url = reverse("usuarios:registro-autor")

    @patch(CAPTCHA, return_value=True)
    def test_captcha_valido_registra_y_no_devuelve_el_token(self, captcha_falso):
        respuesta = self.client.post(self.url, datos_validos(), format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertNotIn("captcha", respuesta.data)
        # Se consultó a Google con el token y la IP de quien se registra.
        captcha_falso.assert_called_once_with("token-captcha", "127.0.0.1")

    @patch(CAPTCHA)
    def test_sin_captcha_devuelve_400_sin_consultar_a_google(self, captcha_falso):
        for valor in (None, ""):
            with self.subTest(captcha=repr(valor)):
                datos = datos_validos()
                if valor is None:
                    del datos["captcha"]
                else:
                    datos["captcha"] = valor

                respuesta = self.client.post(self.url, datos, format="json")

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(list(respuesta.data), ["captcha"])
        captcha_falso.assert_not_called()
        self.assertFalse(Usuario.objects.exists())

    @patch(CAPTCHA, return_value=False)
    def test_captcha_invalido_devuelve_400_y_no_crea_la_cuenta(self, captcha_falso):
        respuesta = self.client.post(self.url, datos_validos(), format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("captcha", respuesta.data)
        self.assertFalse(Usuario.objects.exists())

    @patch(CAPTCHA, side_effect=CaptchaNoDisponible())
    def test_google_no_responde_devuelve_503_y_no_crea_la_cuenta(self, captcha_falso):
        respuesta = self.client.post(self.url, datos_validos(), format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertFalse(Usuario.objects.exists())

    @patch(CAPTCHA, return_value=False)
    def test_sin_captcha_valido_no_revela_si_el_correo_existe(self, captcha_falso):
        """Seguridad: el CAPTCHA va antes que la validación del correo."""
        Usuario.objects.create_user(
            "maria.gomez@ejemplo.com", "ClaveSegura123",
            nombres="María", apellidos="Gómez", afiliacion="Univalle", pais="Colombia",
        )

        respuesta = self.client.post(self.url, datos_validos(clave="debil"), format="json")

        # Solo el error del CAPTCHA: ni "correo" (ya existe) ni "clave" (débil).
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(respuesta.data), ["captcha"])