"""
Pruebas de la ficha pública de una ponencia (HU-40.1a).

Endpoint: GET /api/agenda/presentaciones/{id}/
(PUT y PATCH en la misma ruta son la edición del Comité: HU-37.)

Cubren:
  - Ficha pública (criterio 1): título, resumen, palabras clave, autores con
    afiliación, línea temática, fecha, horario y sala; sin correos, jurados,
    comentarios ni calificaciones.
  - Visibilidad: con la agenda publicada la ve cualquier usuario; en
    borrador, solo el Comité o el Administrador.
  - La edición (PUT y PATCH) sigue siendo exclusiva del Comité.
  - Rendimiento (criterio 2): consultas fijas sin importar cuántos coautores
    tenga el artículo, y respuesta en menos de 1.5 s.
"""

import time as reloj

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import AutorArticulo
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada
from conferencias.models import Conferencia
from core.models import LineaTematica
from revisiones.models import Revision
from usuarios.models import Rol, Usuario

from .models import Presentacion, Sala, Sesion
from .test_editar_agenda import crear_articulo
from .test_salas import crear_conferencia, crear_usuario


class FichaPresentacionTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Agenda publicada con una ponencia de 2 coautores y una revisión del jurado."""
        cls.autor = crear_usuario("autor.hu40@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite.hu40@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu40@ejemplo.com", Rol.Nombre.ADMIN)
        cls.multirol = crear_usuario("multi.hu40@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)
        cls.jurado = Usuario.objects.create_user(
            "jurado.hu40@ejemplo.com", "ClaveSegura123",
            nombres="Julián", apellidos="Evaluador", afiliacion="Universidad Secreta", pais="Colombia",
        )
        cls.jurado.asignar_rol(Rol.Nombre.COMITE)

        cls.conferencia = crear_conferencia(90)
        Conferencia.objects.filter(pk=cls.conferencia.pk).update(agenda_publicada=True)
        cls.dia = dias_de_la_agenda(cls.conferencia)[0]
        cls.franja = franjas_de_la_jornada(cls.conferencia)[0]
        cls.linea = LineaTematica.objects.order_by("id").first()
        cls.sala = Sala.objects.create(
            conferencia=cls.conferencia, nombre="Auditorio", capacidad=200,
            enlace_virtual="https://meet.google.com/abc-defg-hij",
        )

        cls.articulo = crear_articulo(cls.conferencia, cls.linea, cls.autor, "Redes neuronales para agricultura")
        cls.articulo.resumen = "Un modelo ligero para detectar plagas."
        cls.articulo.palabras_clave = "IA, agricultura, visión"
        cls.articulo.save(update_fields=["resumen", "palabras_clave"])
        for orden, (nombre, afiliacion) in enumerate(
            [("Luis Gómez", "Universidad Nacional"), ("María Díaz", "Universidad de Antioquia")], start=1
        ):
            AutorArticulo.objects.create(
                articulo=cls.articulo, orden=orden, nombre_completo=nombre,
                afiliacion=afiliacion, correo=f"coautor{orden}@externo.org",
            )
        Revision.objects.create(
            articulo=cls.articulo, revisor=cls.jurado, comentarios="Comentario confidencial del jurado.",
        )

        cls.sesion = Sesion.objects.create(
            conferencia=cls.conferencia, sala=cls.sala, linea_tematica=cls.linea,
            titulo="Sesión: Sistemas Inteligentes", fecha=cls.dia,
            hora_inicio=cls.franja[0], hora_fin=cls.franja[1], estado="PUBLICADA",
        )
        cls.presentacion = Presentacion.objects.create(
            sesion=cls.sesion, articulo=cls.articulo, sala=cls.sala, fecha=cls.dia,
            hora_inicio=cls.franja[0], hora_fin=cls.franja[1], orden=1, estado="PUBLICADA",
        )

    def setUp(self):
        self.url = reverse("agenda:presentacion-detalle", args=[self.presentacion.pk])
        self.client.force_authenticate(user=self.autor)

    # ------------------------------------------------ Ficha pública
    def test_la_ficha_trae_lo_que_necesita_el_asistente(self):
        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        nombres = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes")
        self.assertEqual(respuesta.data, {
            "id": self.presentacion.id,
            "articulo_id": self.articulo.id,
            "titulo": "Redes neuronales para agricultura",
            "resumen": "Un modelo ligero para detectar plagas.",
            "palabras_clave": ["IA", "agricultura", "visión"],
            "linea_tematica": {"id": self.linea.id, "nombre": self.linea.nombre},
            "autores": [
                {"nombre": "Ana Prueba", "afiliacion": "Universidad del Valle"},
                {"nombre": "Luis Gómez", "afiliacion": "Universidad Nacional"},
                {"nombre": "María Díaz", "afiliacion": "Universidad de Antioquia"},
            ],
            "fecha": self.dia.isoformat(),
            "dia_semana": nombres[self.dia.weekday()],
            "hora_inicio": self.franja[0].strftime("%H:%M"),
            "hora_fin": self.franja[1].strftime("%H:%M"),
            "sala": {"id": self.sala.id, "nombre": "Auditorio",
                     "enlace_virtual": "https://meet.google.com/abc-defg-hij"},
            "sesion": {"id": self.sesion.id, "titulo": "Sesión: Sistemas Inteligentes"},
            "estado": "PUBLICADA",
        })

    def test_no_expone_datos_del_arbitraje_ni_correos(self):
        respuesta = self.client.get(self.url)

        texto = str(respuesta.data)
        for privado in ("@", "Evaluador", "Universidad Secreta", "confidencial", "revision", "puntaje"):
            with self.subTest(privado=privado):
                self.assertNotIn(privado, texto)
    # ------------------------------------------------ Visibilidad
    def test_cualquier_usuario_la_ve_con_la_agenda_publicada(self):
        for usuario, encabezado in ((self.autor, {}), (self.admin, {}), (self.multirol, {})):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.client.get(self.url, **encabezado).status_code, status.HTTP_200_OK)

    def test_en_borrador_solo_la_ven_el_comite_y_el_admin(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=False)

        autor = self.client.get(self.url)
        self.client.force_authenticate(user=self.comite)
        comite = self.client.get(self.url)
        self.client.force_authenticate(user=self.admin)
        admin = self.client.get(self.url)

        self.assertEqual(autor.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIn("aún no ha sido publicada", str(autor.data["detail"]))
        self.assertEqual((comite.status_code, admin.status_code), (200, 200))

    def test_sin_token_401_rol_ajeno_403_e_inexistente_404(self):
        inexistente = self.client.get(reverse("agenda:presentacion-detalle", args=[99999]))
        ajeno = self.client.get(self.url, HTTP_X_ROL_ACTIVO="COMITE")  # el autor no es comité
        self.client.force_authenticate(user=None)
        sin_token = self.client.get(self.url)

        self.assertEqual(inexistente.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(ajeno.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(sin_token.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_editar_sigue_siendo_exclusivo_del_comite(self):
        """Ver la ficha no da permiso de mover la ponencia (HU-37)."""
        respuesta = self.client.patch(self.url, {"hora_inicio": "09:00"}, format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        self.presentacion.refresh_from_db()
        self.assertEqual(self.presentacion.hora_inicio, self.franja[0])

    # ------------------------------------------------ Rendimiento (criterio 2)
    def test_las_consultas_no_crecen_con_los_coautores(self):
        """Todos los coautores llegan en una sola consulta, sean 2 u 8."""
        with CaptureQueriesContext(connection) as con_dos:
            self.client.get(self.url)
        for orden in range(3, 9):
            AutorArticulo.objects.create(
                articulo=self.articulo, orden=orden, nombre_completo=f"Coautor {orden}",
                afiliacion="U", correo=f"extra{orden}@externo.org",
            )
        with CaptureQueriesContext(connection) as con_ocho:
            respuesta = self.client.get(self.url)

        self.assertEqual(len(respuesta.data["autores"]), 9)
        self.assertEqual(len(con_ocho), len(con_dos))

    def test_responde_en_menos_de_1_5_segundos(self):
        inicio = reloj.perf_counter()
        respuesta = self.client.get(self.url)
        duracion = reloj.perf_counter() - inicio

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertLess(duracion, 1.5)