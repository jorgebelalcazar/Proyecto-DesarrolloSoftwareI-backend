"""
Pruebas de la jornada diaria de la agenda en la conferencia (HU-35.1b).

Endpoint: POST, PUT y PATCH /api/conferencias/{id}/ (los mismos de la HU-13).

Cubren la parte de horarios del caso de prueba CP-32 (HU-35.3a):
  - horas de la jornada fuera de orden -> 400 en el campo afectado;
  - un Autor no puede configurar la jornada -> 403.
Y además: jornada por defecto, franjas calculadas sin invadir el almuerzo,
límites de la duración, días de lunes a viernes, agenda publicada de solo
lectura y restricciones de la base de datos.
"""

from datetime import date, time, timedelta

from django.db import IntegrityError, transaction
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from usuarios.models import Rol

from .jornada import dias_de_la_agenda, franjas_del_bloque
from .models import Conferencia
from .test_conferencias import crear_conferencia, crear_usuario, fechas_validas


class JornadaConferenciaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)

    def setUp(self):
        self.conferencia = crear_conferencia(90, 94)
        self.client.force_authenticate(user=self.comite)

    def configurar(self, usuario=None, **jornada):
        """Atajo: PATCH /api/conferencias/{id}/ con los campos de la jornada indicados."""
        self.client.force_authenticate(user=usuario or self.comite)
        return self.client.patch(
            reverse("conferencias:detalle", args=[self.conferencia.pk]), jornada, format="json"
        )

    # ------------------------------------------------- Jornada por defecto
    def test_una_edicion_nueva_trae_la_jornada_por_defecto(self):
        respuesta = self.client.post(reverse("conferencias:lista"), fechas_validas(), format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        datos = respuesta.data
        self.assertEqual(
            (datos["hora_inicio_jornada"], datos["inicio_almuerzo"],
             datos["fin_almuerzo"], datos["hora_fin_jornada"]),
            ("08:00", "12:00", "14:00", "18:00"),
        )
        self.assertEqual(datos["duracion_presentacion_min"], 20)
        self.assertFalse(datos["agenda_publicada"])
        # 4 horas en la mañana y 4 en la tarde, de 20 minutos: 12 + 12 franjas.
        self.assertEqual(len(datos["franjas"]), 24)
        self.assertEqual(datos["franjas"][0], {"inicio": "08:00", "fin": "08:20"})
        self.assertEqual(datos["franjas"][-1], {"inicio": "17:40", "fin": "18:00"})

    # ------------------------------------------- Configurar la jornada
    def test_el_comite_configura_la_jornada_y_las_franjas_no_invaden_el_almuerzo(self):
        respuesta = self.configurar(
            hora_inicio_jornada="07:30", inicio_almuerzo="12:30",
            fin_almuerzo="13:30", hora_fin_jornada="17:00",
            duracion_presentacion_min=45,
        )

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        inicios = [franja["inicio"] for franja in respuesta.data["franjas"]]
        # Mañana: 300 min / 45 = 6 franjas (sobran 30 min antes del almuerzo).
        # Tarde: 210 min / 45 = 4 franjas (sobran 30 min al final).
        self.assertEqual(inicios, [
            "07:30", "08:15", "09:00", "09:45", "10:30", "11:15",
            "13:30", "14:15", "15:00", "15:45",
        ])
        self.assertEqual(respuesta.data["franjas"][5]["fin"], "12:00")

        self.conferencia.refresh_from_db()
        self.assertEqual(self.conferencia.hora_inicio_jornada, time(7, 30))
        self.assertEqual(self.conferencia.duracion_presentacion_min, 45)

    def test_el_admin_tambien_configura_la_jornada(self):
        respuesta = self.configurar(self.admin, duracion_presentacion_min=30)
        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)

    def test_acepta_horas_con_segundos_y_responde_hh_mm(self):
        respuesta = self.configurar(hora_inicio_jornada="07:00:00")

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["hora_inicio_jornada"], "07:00")

    # ---------------------------------- CP-32: jornada incoherente -> 400
    def test_horas_fuera_de_orden_devuelven_400_en_el_campo_afectado(self):
        # Jornada por defecto: 08:00, 12:00, 14:00, 18:00.
        casos = [
            # (campo que queda mal, hora que lo deja antes de la anterior)
            ("inicio_almuerzo", "07:00"),
            ("fin_almuerzo", "11:00"),
            ("hora_fin_jornada", "13:00"),
            # Dos horas iguales tampoco: el almuerzo no puede durar 0 minutos.
            ("fin_almuerzo", "12:00"),
        ]
        for campo, hora in casos:
            with self.subTest(campo=campo, hora=hora):
                respuesta = self.configurar(**{campo: hora})

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(campo, respuesta.data)

        self.conferencia.refresh_from_db()
        self.assertEqual(self.conferencia.inicio_almuerzo, time(12, 0))

    def test_duracion_de_5_a_240_minutos(self):
        # 240 minutos llenan exactamente la mañana y la tarde por defecto.
        for duracion in (5, 240):
            with self.subTest(duracion=duracion):
                respuesta = self.configurar(duracion_presentacion_min=duracion)
                self.assertEqual(respuesta.status_code, status.HTTP_200_OK)

        for duracion in (0, 4, 241, -20):
            with self.subTest(duracion=duracion):
                respuesta = self.configurar(duracion_presentacion_min=duracion)
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("duracion_presentacion_min", respuesta.data)

    def test_una_duracion_que_no_cabe_en_la_tarde_devuelve_400(self):
        respuesta = self.configurar(hora_fin_jornada="15:00", duracion_presentacion_min=90)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            respuesta.data["duracion_presentacion_min"],
            ["Una presentación de 90 minutos no cabe en la tarde (14:00 a 15:00)."],
        )

    def test_una_hora_invalida_devuelve_400(self):
        respuesta = self.configurar(hora_inicio_jornada="25:00")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("HH:MM", str(respuesta.data["hora_inicio_jornada"]))

    # ------------------------------------------- CP-32: bloqueo por rol
    def test_un_autor_no_puede_configurar_la_jornada(self):
        respuesta = self.configurar(self.autor, duracion_presentacion_min=30)

        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        self.conferencia.refresh_from_db()
        self.assertEqual(self.conferencia.duracion_presentacion_min, 20)

    # ----------------------------------------------- Agenda publicada
    def test_agenda_publicada_no_se_cambia_desde_este_endpoint(self):
        respuesta = self.configurar(agenda_publicada=True)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.conferencia.refresh_from_db()
        self.assertFalse(self.conferencia.agenda_publicada)

    def test_con_la_agenda_publicada_la_jornada_no_cambia(self):
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=True)

        cambio = self.configurar(duracion_presentacion_min=30)
        igual = self.configurar(duracion_presentacion_min=20, nombre="Nexo 2027")

        self.assertEqual(cambio.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("publicada", str(cambio.data["duracion_presentacion_min"]))
        # Enviar los mismos valores, o cambiar otros datos, sí se permite.
        self.assertEqual(igual.status_code, status.HTTP_200_OK)

    # -------------------------------------------- Días de lunes a viernes
    def test_la_agenda_solo_tiene_dias_de_lunes_a_viernes(self):
        # El primer viernes desde dentro de 100 días (weekday: 0 = lunes, 4 = viernes).
        base = date.today() + timedelta(days=100)
        viernes = base + timedelta(days=(4 - base.weekday()) % 7)
        conferencia = crear_conferencia(90, 94)
        conferencia.fecha_inicio_evento = viernes
        conferencia.fecha_fin_evento = viernes + timedelta(days=4)  # hasta el martes

        dias = dias_de_la_agenda(conferencia)

        self.assertEqual(dias, [viernes, viernes + timedelta(days=3), viernes + timedelta(days=4)])
        self.assertEqual([dia.weekday() for dia in dias], [4, 0, 1])

    def test_el_detalle_trae_los_dias_de_la_agenda(self):
        respuesta = self.client.get(reverse("conferencias:detalle", args=[self.conferencia.pk]))

        self.assertEqual(respuesta.data["dias_agenda"], dias_de_la_agenda(self.conferencia))

    def test_los_minutos_que_sobran_no_forman_una_franja(self):
        franjas = franjas_del_bloque(time(8, 0), time(9, 0), 25)
        self.assertEqual(franjas, [(time(8, 0), time(8, 25)), (time(8, 25), time(8, 50))])

    # ----------------------------------------- Reglas en la base de datos
    def test_la_base_de_datos_rechaza_una_jornada_fuera_de_orden(self):
        """Aunque se guarde sin pasar por la API, PostgreSQL rechaza la jornada."""
        cambios = {
            "inicio_almuerzo": time(7, 0),
            "fin_almuerzo": time(11, 0),
            "hora_fin_jornada": time(13, 0),
            "duracion_presentacion_min": 0,
        }
        for campo, valor in cambios.items():
            with self.subTest(campo=campo):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Conferencia.objects.filter(pk=self.conferencia.pk).update(**{campo: valor})