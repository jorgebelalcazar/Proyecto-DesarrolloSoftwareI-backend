"""
Pruebas de la publicación oficial de la agenda (HU-38.1b).

Endpoint: GET y PATCH /api/agenda/publicar/

Cubren:
  - Cobertura (criterio 1): sin ponencias programadas no se publica; los
    artículos con aval sin horario se avisan y exigen confirmación; un
    artículo que perdió el aval y sigue en la agenda bloquea la publicación.
  - Publicación (criterio 2): agenda_publicada = True y sesiones y ponencias
    pasan a PUBLICADA. Exclusivo del Comité (403 a Autor y Admin).
  - Después de publicar: no se genera otra propuesta (HU-36) ni se cambia la
    jornada (HU-35), pero el comité todavía puede editar (HU-37).
"""

from unittest.mock import patch

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Presentacion, Sala, Sesion
from .test_editar_agenda import crear_articulo
from .test_salas import crear_conferencia, crear_usuario


class PublicarAgendaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Edición vigente con una sala y una sesión de 2 ponencias en borrador."""
        cls.comite = crear_usuario("comite.hu38@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu38@ejemplo.com", Rol.Nombre.ADMIN)
        cls.autor = crear_usuario("autor.hu38@ejemplo.com", Rol.Nombre.AUTOR)
        cls.multirol = crear_usuario("multi.hu38@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)

        cls.conferencia = crear_conferencia(90)
        cls.linea = LineaTematica.objects.order_by("id").first()
        cls.sala = Sala.objects.create(conferencia=cls.conferencia, nombre="Sala 1", capacidad=40)
        cls.dia = dias_de_la_agenda(cls.conferencia)[0]
        cls.franjas = franjas_de_la_jornada(cls.conferencia)

    def setUp(self):
        self.url = reverse("agenda:agenda-publicar")
        self.client.force_authenticate(user=self.comite)
        self.agendado_1 = crear_articulo(self.conferencia, self.linea, self.autor, "Agendado 1")
        self.agendado_2 = crear_articulo(self.conferencia, self.linea, self.autor, "Agendado 2")
        self.sesion = Sesion.objects.create(
            conferencia=self.conferencia, sala=self.sala, linea_tematica=self.linea,
            titulo="Sesión 1", fecha=self.dia,
            hora_inicio=self.franjas[0][0], hora_fin=self.franjas[1][1],
        )
        for orden, articulo in enumerate((self.agendado_1, self.agendado_2)):
            Presentacion.objects.create(
                sesion=self.sesion, articulo=articulo, sala=self.sala, fecha=self.dia,
                hora_inicio=self.franjas[orden][0], hora_fin=self.franjas[orden][1], orden=orden + 1,
            )

    def publicar(self, usuario=None, **cuerpo):
        """Atajo: PATCH /api/agenda/publicar/ como "usuario" (por defecto, el Comité)."""
        self.client.force_authenticate(user=usuario or self.comite)
        return self.client.patch(self.url, cuerpo, format="json")

    def publicada(self):
        """Valor actual de agenda_publicada en la base de datos."""
        return Conferencia.objects.get(pk=self.conferencia.pk).agenda_publicada

    # ------------------------------------------------ Revisión (GET)
    def test_el_resumen_muestra_la_cobertura_antes_de_publicar(self):
        sin_horario = crear_articulo(self.conferencia, self.linea, self.autor, "Sin horario")

        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data, {
            "conferencia_id": self.conferencia.id,
            "agenda_publicada": False,
            "sesiones": 1,
            "presentaciones": 2,
            "articulos_con_aval": 3,
            "sin_horario": [{"articulo_id": sin_horario.id, "titulo": "Sin horario"}],
            "sin_aval_en_agenda": [],
            "puede_publicar": True,
        })

    # ------------------------------------------------ Publicar (PATCH)
    def test_publicar_marca_la_conferencia_y_pasa_todo_a_publicada(self):
        respuesta = self.publicar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["detail"], "La agenda quedó publicada.")
        self.assertTrue(respuesta.data["agenda_publicada"])
        self.assertTrue(self.publicada())
        self.assertEqual(set(Sesion.objects.values_list("estado", flat=True)), {"PUBLICADA"})
        self.assertEqual(set(Presentacion.objects.values_list("estado", flat=True)), {"PUBLICADA"})

    def test_sin_ponencias_programadas_no_se_publica(self):
        Sesion.objects.all().delete()

        respuesta = self.publicar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("No hay sesiones programadas", str(respuesta.data["detail"]))
        self.assertFalse(self.publicada())
    def test_articulos_sin_horario_piden_confirmacion(self):
        sin_horario = crear_articulo(self.conferencia, self.linea, self.autor, "Sin horario")

        sin_confirmar = self.publicar()

        self.assertEqual(sin_confirmar.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("confirmar_sin_horario", str(sin_confirmar.data["detail"]))
        self.assertEqual(sin_confirmar.data["sin_horario"][0]["articulo_id"], sin_horario.id)
        self.assertFalse(self.publicada())

        confirmada = self.publicar(confirmar_sin_horario=True)

        self.assertEqual(confirmada.status_code, status.HTTP_200_OK)
        self.assertTrue(self.publicada())
        # El aviso sigue en la respuesta, para que el comité sepa qué quedó afuera.
        self.assertEqual(len(confirmada.data["sin_horario"]), 1)

    def test_un_articulo_que_perdio_el_aval_bloquea_la_publicacion(self):
        Articulo.objects.filter(pk=self.agendado_2.pk).update(estado=Articulo.Estado.NO_SELECCIONADO)

        resumen = self.client.get(self.url)
        respuesta = self.publicar(confirmar_sin_horario=True)

        self.assertFalse(resumen.data["puede_publicar"])
        self.assertEqual(
            resumen.data["sin_aval_en_agenda"],
            [{"articulo_id": self.agendado_2.id, "titulo": "Agendado 2", "estado": "NO_SELECCIONADO"}],
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("ya no tienen aval", str(respuesta.data["detail"]))
        self.assertFalse(self.publicada())

    def test_no_se_publica_dos_veces(self):
        self.publicar()

        respuesta = self.publicar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("ya está publicada", str(respuesta.data["detail"]))

    def test_la_confirmacion_debe_ser_verdadero_o_falso(self):
        respuesta = self.publicar(confirmar_sin_horario="quizás")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("confirmar_sin_horario", respuesta.data)

    def test_sin_edicion_vigente_devuelve_400(self):
        with patch.object(Conferencia.objects, "vigente", return_value=None):
            revisar = self.client.get(self.url)
            publicar = self.publicar()

        self.assertEqual(revisar.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(publicar.status_code, status.HTTP_400_BAD_REQUEST)

    # ------------------------------------------------ Permisos
    def test_exclusivo_del_comite(self):
        for usuario in (self.autor, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.assertEqual(self.publicar(usuario).status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.publicada())

        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.patch(self.url, {}, format="json").status_code,
                         status.HTTP_401_UNAUTHORIZED)

    def test_multirol_respeta_x_rol_activo(self):
        self.client.force_authenticate(user=self.multirol)

        como_autor = self.client.patch(self.url, {}, format="json", HTTP_X_ROL_ACTIVO="AUTOR")
        como_comite = self.client.patch(self.url, {}, format="json", HTTP_X_ROL_ACTIVO="COMITE")

        self.assertEqual(como_autor.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(como_comite.status_code, status.HTTP_200_OK)

    # ------------------------------------------------ Después de publicar
    def test_despues_de_publicar_no_se_regenera_ni_cambia_la_jornada(self):
        self.publicar()

        generar = self.client.post(reverse("agenda:agenda-generar-ia"))
        jornada = self.client.patch(
            reverse("conferencias:detalle", args=[self.conferencia.pk]),
            {"duracion_presentacion_min": 30}, format="json",
        )

        self.assertEqual(generar.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(jornada.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Presentacion.objects.count(), 2)

    def test_despues_de_publicar_el_comite_aun_resuelve_imprevistos(self):
        self.publicar()
        ponencia = Presentacion.objects.get(articulo=self.agendado_2)

        respuesta = self.client.patch(
            reverse("agenda:presentacion-detalle", args=[ponencia.pk]),
            {"hora_inicio": self.franjas[2][0].strftime("%H:%M")}, format="json",
        )

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        ponencia.refresh_from_db()
        self.assertEqual((ponencia.hora_inicio, ponencia.estado), (self.franjas[2][0], "PUBLICADA"))