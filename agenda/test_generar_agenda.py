"""
Pruebas de la propuesta automática de agenda (HU-36).

Endpoint: POST /api/agenda/generar-ia/

Cubren los casos de prueba de QA:
  - CP-33a (HU-36.3a): solo entran los artículos con aval; RECHAZADO,
    POSTULADO, NO_SELECCIONADO, DESHABILITADO, etc. quedan fuera.
  - CP-33b (HU-36.3b): 0 choques de sala y de ponente, auditado sobre lo que
    quedó guardado en la base de datos.
Y además: líneas temáticas en sesiones continuas, artículos que no caben,
borrador que se reemplaza, agenda publicada, IA con clave en el encabezado y
sin datos personales, respaldo cuando la IA falla o responde mal, permisos.

Ninguna prueba se conecta con Gemini: la llamada se reemplaza con mock.
"""

import json
from collections import Counter
from datetime import time, timedelta
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, AutorArticulo
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol, Usuario

from .excepciones import AgendaNoGenerable
from .models import Presentacion, Sala, Sesion
from .services.agenda_builder_service import (
    ConflictoAgendaError,
    persistir_borrador_agenda,
    validar_cero_choques,
)

URLOPEN = "agenda.services.ia_agenda_service.urllib.request.urlopen"


def crear_usuario(correo, *roles, nombres="Ana", apellidos="Prueba"):
    """Crea un usuario de prueba con los roles indicados."""
    usuario = Usuario.objects.create_user(
        correo, "ClaveSegura123",
        nombres=nombres, apellidos=apellidos,
        afiliacion="Universidad del Valle", pais="Colombia",
    )
    for rol in roles:
        usuario.asignar_rol(rol)
    return usuario


def respuesta_gemini(asignaciones):
    """Simula la respuesta HTTP de Gemini con el arreglo JSON indicado."""
    cuerpo = {"candidates": [{"content": {"parts": [{"text": json.dumps(asignaciones)}]}}]}
    respuesta = MagicMock()
    respuesta.__enter__.return_value.read.return_value = json.dumps(cuerpo).encode("utf-8")
    return respuesta


@override_settings(GEMINI_API_KEY="")  # sin clave: nunca se llama a la IA real
class GenerarAgendaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """
        Edición de un solo día (un lunes) con una jornada corta: 08:00-09:00 y
        10:00-11:00, presentaciones de 30 minutos. Son 4 franjas por sala:
        08:00, 08:30 | almuerzo | 10:00, 10:30. Con 2 salas caben 8 ponencias.
        """
        ahora = timezone.now()
        base = timezone.localdate() + timedelta(days=100)
        lunes = base + timedelta(days=(0 - base.weekday()) % 7)
        cls.conferencia = Conferencia.objects.create(
            nombre="Nexo 2027",
            limite_postulacion=ahora - timedelta(days=40),
            limite_revision=ahora - timedelta(days=30),
            limite_correccion=ahora - timedelta(days=20),
            limite_version_final=ahora + timedelta(days=10),
            fecha_inicio_evento=lunes,
            fecha_fin_evento=lunes,
            hora_inicio_jornada=time(8, 0),
            inicio_almuerzo=time(9, 0),
            fin_almuerzo=time(10, 0),
            hora_fin_jornada=time(11, 0),
            duracion_presentacion_min=30,
        )
        cls.lunes = lunes
        cls.sala_1 = Sala.objects.create(conferencia=cls.conferencia, nombre="Sala 1", capacidad=40)
        cls.sala_2 = Sala.objects.create(conferencia=cls.conferencia, nombre="Sala 2", capacidad=40)
        cls.ia = LineaTematica.objects.get(nombre="Sistemas Inteligentes")
        cls.software = LineaTematica.objects.get(nombre="Sistemas de Software")
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.contador = 0

    def setUp(self):
        self.url = reverse("agenda:agenda-generar-ia")
        self.client.force_authenticate(user=self.comite)

    def articulo(self, linea=None, estado=Articulo.Estado.CON_AVAL_PRESENTACION, autor=None, coautores=()):
        """Crea un artículo con su autor (uno nuevo si no se indica) y sus coautores."""
        type(self).contador += 1
        numero = self.contador
        autor = autor or crear_usuario(f"autor{numero}@ejemplo.com", Rol.Nombre.AUTOR)
        articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=linea or self.ia,
            autor_responsable=autor,
            titulo=f"Artículo {numero}",
            resumen="Resumen.",
            palabras_clave="prueba",
            estado=estado,
        )
        for orden, correo in enumerate(coautores, start=1):
            AutorArticulo.objects.create(
                articulo=articulo, orden=orden, nombre_completo="Coautor", afiliacion="U", correo=correo,
            )
        return articulo

    def generar(self, usuario=None):
        """Atajo: POST /api/agenda/generar-ia/ como "usuario" (por defecto, el Comité)."""
        self.client.force_authenticate(user=usuario or self.comite)
        return self.client.post(self.url)

    def ubicacion(self, articulo):
        """(sala, hora de inicio) en que quedó el artículo."""
        presentacion = Presentacion.objects.get(articulo=articulo)
        return presentacion.sala.nombre, presentacion.hora_inicio.strftime("%H:%M")
    # --------------------------------------------------------- CP-33a
    def test_solo_entran_los_articulos_con_aval(self):
        con_aval = [
            self.articulo(estado=Articulo.Estado.CON_AVAL_PRESENTACION),
            self.articulo(estado=Articulo.Estado.CON_AVAL_PUBLICACION),
        ]
        for estado in ("POSTULADO", "EN_REVISION", "APROBADO", "RECHAZADO", "NO_SELECCIONADO"):
            self.articulo(estado=estado)
        retirado = self.articulo()
        retirado.deshabilitar(self.comite, "Retirado por el comité para la prueba.")

        respuesta = self.generar()

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(respuesta.data["total_articulos_avalados"], 2)
        self.assertEqual(
            set(Presentacion.objects.values_list("articulo_id", flat=True)),
            {articulo.id for articulo in con_aval},
        )

    # --------------------------------------------------------- CP-33b
    def test_cero_choques_de_sala_y_de_ponente(self):
        """Auditoría sobre lo guardado: ninguna sala ni ningún ponente en dos lugares a la vez."""
        ana = crear_usuario("ana@ejemplo.com", Rol.Nombre.AUTOR)
        self.articulo(self.ia, autor=ana)
        self.articulo(self.software, coautores=["ANA@Ejemplo.com"])
        self.articulo(self.software, coautores=["luis@externo.org"])
        self.articulo(self.ia, coautores=["Luis@Externo.org"])
        self.articulo(self.ia)
        self.articulo(self.software)

        self.assertEqual(self.generar().status_code, status.HTTP_201_CREATED)

        presentaciones = Presentacion.objects.select_related("articulo__autor_responsable")
        salas = Counter((p.fecha, p.hora_inicio, p.sala_id) for p in presentaciones)
        self.assertEqual(max(salas.values()), 1)

        ponentes = Counter()
        for p in presentaciones:
            correos = {p.articulo.autor_responsable.correo.lower()}
            correos.update(c.lower() for c in p.articulo.coautores.values_list("correo", flat=True))
            ponentes.update((p.fecha, p.hora_inicio, correo) for correo in correos)
        self.assertEqual(max(ponentes.values()), 1)
        self.assertEqual(presentaciones.count(), 6)

    def test_un_autor_que_es_coautor_de_otro_articulo_no_queda_en_paralelo(self):
        ana = crear_usuario("ana@ejemplo.com", Rol.Nombre.AUTOR)
        propio = self.articulo(self.ia, autor=ana)
        ajeno = self.articulo(self.software, coautores=["Ana@Ejemplo.com"])

        self.generar()

        self.assertNotEqual(self.ubicacion(propio)[1], self.ubicacion(ajeno)[1])

    # -------------------------------------------- Sesiones por línea temática
    def test_una_linea_sigue_en_su_sala_y_el_almuerzo_parte_la_sesion(self):
        articulos = [self.articulo(self.ia) for _ in range(3)]
        otro = self.articulo(self.software)

        self.generar()

        self.assertEqual(
            [self.ubicacion(articulo) for articulo in articulos],
            [("Sala 1", "08:00"), ("Sala 1", "08:30"), ("Sala 1", "10:00")],
        )
        # La otra línea corre en paralelo, en la otra sala.
        self.assertEqual(self.ubicacion(otro), ("Sala 2", "08:00"))
        sesiones = list(Sesion.objects.order_by("sala__nombre", "hora_inicio").values_list(
            "sala__nombre", "hora_inicio", "hora_fin"))
        self.assertEqual(sesiones, [
            ("Sala 1", time(8, 0), time(9, 0)),
            ("Sala 1", time(10, 0), time(10, 30)),
            ("Sala 2", time(8, 0), time(8, 30)),
        ])

    def test_las_sesiones_de_una_sala_nunca_se_cruzan(self):
        for _ in range(4):
            self.articulo(self.ia)
        for _ in range(4):
            self.articulo(self.software)

        self.generar()

        for sesion in Sesion.objects.all():
            cruzadas = Sesion.objects.filter(
                sala=sesion.sala, fecha=sesion.fecha,
                hora_inicio__lt=sesion.hora_fin, hora_fin__gt=sesion.hora_inicio,
            ).exclude(pk=sesion.pk)
            self.assertFalse(cruzadas.exists())
            self.assertEqual(
                set(sesion.presentaciones.values_list("articulo__linea_tematica", flat=True)),
                {sesion.linea_tematica_id},
            )

    def test_dos_lineas_seguidas_en_la_misma_sala_son_dos_sesiones(self):
        Sala.objects.filter(pk=self.sala_2.pk).delete()
        inteligentes = self.articulo(self.ia)
        software = self.articulo(self.software)

        self.generar()

        self.assertEqual(self.ubicacion(inteligentes), ("Sala 1", "08:00"))
        self.assertEqual(self.ubicacion(software), ("Sala 1", "08:30"))
        self.assertEqual(Sesion.objects.count(), 2)

    # ------------------------------------------------ Lo que no cabe
    def test_los_articulos_que_no_caben_se_informan(self):
        articulos = [self.articulo() for _ in range(9)]  # caben 8

        respuesta = self.generar()

        self.assertEqual(respuesta.data["total_programados"], 8)
        self.assertEqual(
            respuesta.data["no_programados"],
            [{"articulo_id": articulos[-1].id, "titulo": articulos[-1].titulo}],
        )

    # ------------------------------------------------- Borrador
    def test_guarda_un_borrador_y_regenerar_lo_reemplaza(self):
        for _ in range(3):
            self.articulo()

        primera = self.generar()
        segunda = self.generar()

        self.assertEqual(segunda.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Presentacion.objects.count(), 3)
        self.assertFalse(Sesion.objects.filter(pk=primera.data["sesiones"][0]["sesion_id"]).exists())
        self.assertEqual(set(Sesion.objects.values_list("estado", flat=True)), {"BORRADOR"})
        self.assertEqual(set(Presentacion.objects.values_list("estado", flat=True)), {"BORRADOR"})

    def test_sin_articulos_con_aval_borra_el_borrador_anterior(self):
        articulo = self.articulo()
        self.generar()
        Articulo.objects.filter(pk=articulo.pk).update(estado=Articulo.Estado.NO_SELECCIONADO)

        respuesta = self.generar()

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(respuesta.data["motor_utilizado"], "NINGUNO")
        self.assertEqual(respuesta.data["sesiones"], [])
        self.assertFalse(Sesion.objects.exists())

    def test_con_la_agenda_publicada_no_se_genera_otra(self):
        self.articulo()
        self.generar()
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=True)

        respuesta = self.generar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("publicada", respuesta.data["detail"])
        self.assertEqual(Presentacion.objects.count(), 1)

    @override_settings(GEMINI_API_KEY="clave-de-prueba")
    def test_con_la_agenda_publicada_ni_siquiera_se_consulta_la_ia(self):
        self.articulo()
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=True)

        with patch(URLOPEN) as urlopen:
            respuesta = self.generar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        urlopen.assert_not_called()

    def test_si_publican_mientras_se_genera_no_se_guarda_el_borrador(self):
        """La segunda revisión, ya con la fila bloqueada, impide pisar una agenda recién publicada."""
        articulo = self.articulo()
        en_memoria = Conferencia.objects.get(pk=self.conferencia.pk)  # aún sin publicar
        Conferencia.objects.filter(pk=self.conferencia.pk).update(agenda_publicada=True)
        asignacion = {
            "articulo_id": articulo.id, "linea_tematica_id": self.ia.id, "sala_id": self.sala_1.id,
            "fecha": self.lunes, "hora_inicio": time(8, 0), "hora_fin": time(8, 30),
        }

        with self.assertRaises(AgendaNoGenerable):
            persistir_borrador_agenda(en_memoria, [asignacion])

        self.assertFalse(Sesion.objects.exists())

    def test_sin_salas_o_sin_edicion_vigente_devuelve_400(self):
        Sala.objects.all().delete()
        sin_salas = self.generar()
        Conferencia.objects.all().delete()
        sin_edicion = self.generar()

        self.assertEqual(sin_salas.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("sala", sin_salas.data["detail"])
        self.assertEqual(sin_edicion.status_code, status.HTTP_400_BAD_REQUEST)
    # ------------------------------------------------ Respuesta
    def test_la_respuesta_trae_lo_que_lee_el_front(self):
        autor = crear_usuario("maria@ejemplo.com", Rol.Nombre.AUTOR, nombres="María", apellidos="Gómez")
        articulo = self.articulo(autor=autor)

        respuesta = self.generar()

        self.assertEqual(respuesta.data["motor_utilizado"], "FALLBACK_DETERMINISTICO")
        self.assertEqual((respuesta.data["sesiones_creadas"], respuesta.data["presentaciones_creadas"]), (1, 1))
        sesion = respuesta.data["sesiones"][0]
        self.assertEqual(
            (sesion["sala_nombre"], sesion["linea_tematica"], sesion["hora_inicio"], sesion["hora_fin"]),
            ("Sala 1", "Sistemas Inteligentes", "08:00", "08:30"),
        )
        self.assertEqual(sesion["presentaciones"][0], {
            "presentacion_id": Presentacion.objects.get().id,
            "articulo_id": articulo.id,
            "titulo": articulo.titulo,
            "autor_nombre": "María Gómez",
            "hora_inicio": "08:00",
            "hora_fin": "08:30",
            "orden": 1,
        })
        # Nada de datos internos: ni correos ni llaves de ponentes.
        self.assertNotIn("@", json.dumps(respuesta.data, default=str))

    # ------------------------------------------------ Permisos
    def test_permisos(self):
        admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        autor = crear_usuario("solo-autor@ejemplo.com", Rol.Nombre.AUTOR)

        self.assertEqual(self.generar(admin).status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.generar(autor).status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    # ------------------------------------------------ IA (Gemini)
    @override_settings(GEMINI_API_KEY="clave-de-prueba")
    def test_con_clave_usa_la_ia_sin_enviar_datos_personales(self):
        ana = crear_usuario("ana@ejemplo.com", Rol.Nombre.AUTOR, nombres="Ana", apellidos="Secreta")
        a = self.articulo(self.ia, autor=ana, coautores=["coautor@externo.org"])
        b = self.articulo(self.software)
        lunes = self.lunes.isoformat()
        propuesta = [
            {"articulo_id": a.id, "sala_id": self.sala_1.id, "fecha": lunes, "hora_inicio": "08:00"},
            {"articulo_id": b.id, "sala_id": self.sala_2.id, "fecha": lunes, "hora_inicio": "08:00"},
        ]

        with patch(URLOPEN, return_value=respuesta_gemini(propuesta)) as urlopen:
            respuesta = self.generar()

        self.assertEqual(respuesta.data["motor_utilizado"], "IA_GEMINI")
        peticion = urlopen.call_args.args[0]
        self.assertEqual(peticion.get_header("X-goog-api-key"), "clave-de-prueba")
        self.assertNotIn("key=", peticion.full_url)
        enviado = peticion.data.decode("utf-8")
        for dato_personal in ("ana@ejemplo.com", "coautor@externo.org", "Secreta", a.titulo):
            self.assertNotIn(dato_personal, enviado)
        self.assertIn("P1", enviado)  # los ponentes viajan como códigos anónimos

    @override_settings(GEMINI_API_KEY="clave-de-prueba")
    def test_si_la_ia_responde_con_choques_se_usa_el_respaldo(self):
        a, b = self.articulo(), self.articulo()
        lunes = self.lunes.isoformat()
        con_choque = [
            {"articulo_id": a.id, "sala_id": self.sala_1.id, "fecha": lunes, "hora_inicio": "08:00"},
            {"articulo_id": b.id, "sala_id": self.sala_1.id, "fecha": lunes, "hora_inicio": "08:00"},
        ]

        with patch(URLOPEN, return_value=respuesta_gemini(con_choque)), \
                self.assertLogs("agenda.services.ia_agenda_service", level="WARNING"):
            respuesta = self.generar()

        self.assertEqual(respuesta.data["motor_utilizado"], "FALLBACK_DETERMINISTICO")
        self.assertEqual(Presentacion.objects.filter(sala=self.sala_1, hora_inicio=time(8, 0)).count(), 1)

    @override_settings(GEMINI_API_KEY="clave-de-prueba")
    def test_si_la_ia_falla_u_omite_articulos_se_usa_el_respaldo(self):
        a, _ = self.articulo(), self.articulo()
        incompleta = [{"articulo_id": a.id, "sala_id": self.sala_1.id,
                       "fecha": self.lunes.isoformat(), "hora_inicio": "08:00"}]
        casos = {
            "sin red": {"side_effect": URLError("sin conexión")},
            "tiempo agotado": {"side_effect": TimeoutError()},
            "omite un artículo": {"return_value": respuesta_gemini(incompleta)},
            "hora inexistente": {"return_value": respuesta_gemini([{**incompleta[0], "hora_inicio": "09:00"}])},
        }
        for caso, simulacion in casos.items():
            with self.subTest(caso=caso):
                with patch(URLOPEN, **simulacion), self.assertLogs(level="WARNING"):
                    respuesta = self.generar()

                self.assertEqual(respuesta.data["motor_utilizado"], "FALLBACK_DETERMINISTICO")
                self.assertEqual(respuesta.data["total_programados"], 2)

    def test_sin_clave_no_se_llama_a_la_ia(self):
        self.articulo()

        with patch(URLOPEN) as urlopen:
            respuesta = self.generar()

        urlopen.assert_not_called()
        self.assertEqual(respuesta.data["motor_utilizado"], "FALLBACK_DETERMINISTICO")


class VerificadorDeChoquesTests(APITestCase):
    """El verificador de HU-36.1b, sin base de datos de por medio."""

    def setUp(self):
        self.dia = timezone.localdate()
        self.huecos = {
            (self.dia, time(8, 0), time(8, 30), sala) for sala in (1, 2)
        } | {(self.dia, time(8, 30), time(9, 0), 1)}
        self.ponentes = {10: {"ana@x.org"}, 20: {"luis@x.org"}, 30: {"ana@x.org"}}

    def item(self, articulo_id, sala_id, inicio=time(8, 0), fin=time(8, 30)):
        return {"articulo_id": articulo_id, "linea_tematica_id": 1, "sala_id": sala_id,
                "fecha": self.dia, "hora_inicio": inicio, "hora_fin": fin}

    def test_una_propuesta_sin_choques_pasa(self):
        validar_cero_choques(
            [self.item(10, 1), self.item(20, 2), self.item(30, 1, time(8, 30), time(9, 0))],
            self.ponentes, self.huecos,
        )

    def test_cada_regla_dura_se_detecta(self):
        casos = {
            "hueco inexistente": [self.item(10, 2, time(8, 30), time(9, 0))],
            "artículo repetido": [self.item(10, 1), self.item(10, 2)],
            "choque de sala": [self.item(10, 1), self.item(20, 1)],
            "choque de ponente": [self.item(10, 1), self.item(30, 2)],
        }
        for caso, propuesta in casos.items():
            with self.subTest(caso=caso):
                with self.assertRaises(ConflictoAgendaError):
                    validar_cero_choques(propuesta, self.ponentes, self.huecos)