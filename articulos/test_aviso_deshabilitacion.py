"""
Pruebas del aviso por correo al autor cuando el Comité deshabilita su artículo (HU-21).

Endpoint: PATCH /api/articulos/{id}/deshabilitar/

Cubren:
  - el autor responsable recibe UN correo, en texto y en HTML, con el título,
    la edición, la fecha y el motivo;
  - el motivo sale tal cual en el texto plano y escapado en el HTML (no se
    puede inyectar HTML en el correo);
  - no se envía nada si el motivo es inválido, si ya estaba deshabilitado o
    si quien lo intenta no es del Comité;
  - si el servidor de correo falla, el retiro igual queda hecho, el error va
    al log y la respuesta dice "aviso_enviado": false.

Django guarda los correos de las pruebas en django.core.mail.outbox: no se
envía nada de verdad.
"""

from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Articulo
from .test_deshabilitar_articulo import MOTIVO, crear_usuario


class AvisoDeshabilitacionTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        ahora = timezone.now()
        hoy = timezone.localdate()
        cls.conferencia = Conferencia.objects.create(
            nombre="Nexo 2027",
            limite_postulacion=ahora + timedelta(days=30),
            limite_revision=ahora + timedelta(days=45),
            limite_correccion=ahora + timedelta(days=60),
            limite_version_final=ahora + timedelta(days=75),
            fecha_inicio_evento=hoy + timedelta(days=90),
            fecha_fin_evento=hoy + timedelta(days=92),
        )

    def setUp(self):
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo="Redes neuronales para el agro",
            resumen="Resumen.", palabras_clave="IA",
        )
        self.url = reverse("articulos:deshabilitar", args=[self.articulo.id])
        self.client.force_authenticate(user=self.comite)

    def deshabilitar(self, motivo=MOTIVO):
        return self.client.patch(self.url, {"motivo": motivo}, format="json")

    # ------------------------------------------------- El aviso al autor
    def test_el_autor_recibe_un_correo_con_el_motivo(self):
        respuesta = self.deshabilitar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertTrue(respuesta.data["aviso_enviado"])
        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertEqual(correo.to, ["autor@ejemplo.com"])
        self.assertEqual(correo.subject, "Nexo · Tu artículo fue retirado de la conferencia")

        self.articulo.refresh_from_db()
        fecha = timezone.localtime(self.articulo.fecha_deshabilitacion)
        for dato in (
            "Hola Ana", "Redes neuronales para el agro", "Nexo 2027", MOTIVO,
            f"{fecha:%d/%m/%Y} a las {fecha:%H:%M}",
        ):
            with self.subTest(dato=dato):
                self.assertIn(dato, correo.body)

    def test_el_correo_tambien_va_en_html(self):
        self.deshabilitar()

        html, tipo = mail.outbox[0].alternatives[0]
        self.assertEqual(tipo, "text/html")
        self.assertIn(MOTIVO, html)
        self.assertIn("Redes neuronales para el agro", html)

    def test_el_motivo_no_puede_inyectar_html(self):
        motivo = 'No cumple la plantilla. <a href="http://x.co">Ver</a> & "más"'

        self.deshabilitar(motivo)

        correo = mail.outbox[0]
        html = correo.alternatives[0][0]
        self.assertNotIn('<a href="http://x.co">', html)
        self.assertIn("&lt;a href=", html)
        # En el texto plano el motivo llega exactamente como lo escribió el Comité.
        self.assertIn(motivo, correo.body)

    # ----------------------------------------- Cuándo NO se envía nada
    def test_sin_motivo_valido_no_se_envia_correo(self):
        self.assertEqual(self.deshabilitar("corto").status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(mail.outbox, [])

    def test_si_ya_estaba_deshabilitado_no_se_repite_el_correo(self):
        self.deshabilitar()

        segunda = self.deshabilitar("Otro motivo distinto al primero.")

        self.assertEqual(segunda.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(len(mail.outbox), 1)

    def test_si_no_es_del_comite_no_se_envia_correo(self):
        self.client.force_authenticate(user=self.autor)

        self.assertEqual(self.deshabilitar().status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(mail.outbox, [])

    # ------------------------------------- Si el servidor de correo falla
    @patch("articulos.notificaciones.send_mail", side_effect=OSError("SMTP caído"))
    def test_si_el_correo_falla_el_retiro_igual_queda_hecho(self, enviar):
        with self.assertLogs("articulos.notificaciones", level="ERROR") as registro:
            respuesta = self.deshabilitar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertFalse(respuesta.data["aviso_enviado"])
        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.DESHABILITADO)
        self.assertIn("autor@ejemplo.com", registro.output[0])