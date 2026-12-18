"""
Pruebas de edición manual de la agenda y detección de choques (HU-37).

Endpoints:
- GET, PUT y PATCH /api/agenda/sesiones/{id}/
- GET, PUT y PATCH /api/agenda/presentaciones/{id}/

Cubren:
- Permisos: 401 sin token, 403 a AUTOR y ADMIN, 403 con X-Rol-Activo: AUTOR
  en usuario multi-rol, y 200 con rol activo COMITE.
- Edición exitosa con PATCH y PUT (recalculando hora_fin si se omite, sin
  alterar estado, articulo ni orden, que son de solo lectura).
- Consistencia: la ponencia siempre queda dentro de su sesión (pasa a la
  sesión que cubre el horario, amplía una contigua o crea una nueva) y una
  sesión que queda vacía se elimina.
- Movimiento de una sesión completa desplazando sus presentaciones sin choques
  temporales (tanto hacia adelante como hacia atrás).
- Detección de choques (HTTP 400): misma sala/bloque, traslape parcial,
  mismo autor responsable en salas paralelas, coautor en salas paralelas sin
  importar mayúsculas, y colisión al mover una sesión (sin dejar cambios parciales).
- Validación de reglas de jornada: fin de semana, almuerzo, franja
  inexistente, sala de otra edición, bloque que ya empezó y encoger sesión
  dejando presentaciones afuera.
- Restricciones HTTP y de base de datos: 405 en DELETE, 404 inexistente e
  IntegrityError directo en la tabla presentacion.
"""

from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, AutorArticulo
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Presentacion, Sala, Sesion
from .test_salas import crear_conferencia, crear_usuario


def crear_articulo(conferencia, linea, autor, titulo, coautores=()):
    """Crea un artículo con aval para presentación y sus coautores opcionales."""
    articulo = Articulo.objects.create(
        conferencia=conferencia,
        linea_tematica=linea,
        autor_responsable=autor,
        titulo=titulo,
        resumen="Resumen de prueba.",
        palabras_clave="ia, agenda",
        estado=Articulo.Estado.CON_AVAL_PRESENTACION,
    )
    for orden, correo in enumerate(coautores, start=1):
        AutorArticulo.objects.create(
            articulo=articulo,
            nombre_completo=f"Coautor {orden}",
            afiliacion="Universidad del Valle",
            correo=correo,
            orden=orden,
        )
    return articulo


class EditarAgendaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.comite = crear_usuario("comite.hu37@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin.hu37@ejemplo.com", Rol.Nombre.ADMIN)
        cls.autor_1 = crear_usuario("autor1.hu37@ejemplo.com", Rol.Nombre.AUTOR)
        cls.autor_2 = crear_usuario("autor2.hu37@ejemplo.com", Rol.Nombre.AUTOR)
        cls.autor_3 = crear_usuario("autor3.hu37@ejemplo.com", Rol.Nombre.AUTOR)
        cls.multirol = crear_usuario(
            "multi.hu37@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR
        )

        cls.vigente = crear_conferencia(90)
        cls.pasada = crear_conferencia(-30, nombre="Nexo 2026")
        cls.linea = LineaTematica.objects.order_by("id").first()

        cls.dias = dias_de_la_agenda(cls.vigente)
        cls.dia_1 = cls.dias[0]
        cls.dia_2 = cls.dias[1]
        cls.franjas = franjas_de_la_jornada(cls.vigente)

        cls.sala_1 = Sala.objects.create(conferencia=cls.vigente, nombre="Sala 1", capacidad=40)
        cls.sala_2 = Sala.objects.create(conferencia=cls.vigente, nombre="Sala 2", capacidad=50)
        cls.sala_pasada = Sala.objects.create(
            conferencia=cls.pasada, nombre="Sala Vieja", capacidad=30
        )

    def setUp(self):
        self.client.force_authenticate(user=self.comite)
        self.art_1 = crear_articulo(
            self.vigente, self.linea, self.autor_1, "Artículo 1", ["Maria@Univalle.edu.co"]
        )
        self.art_2 = crear_articulo(self.vigente, self.linea, self.autor_2, "Artículo 2")
        self.art_3 = crear_articulo(
            self.vigente, self.linea, self.autor_3, "Artículo 3", ["maria@univalle.edu.co"]
        )

        self.sesion_1 = Sesion.objects.create(
            conferencia=self.vigente,
            linea_tematica=self.linea,
            sala=self.sala_1,
            titulo="Sesión A",
            fecha=self.dia_1,
            hora_inicio=self.franjas[0][0],
            hora_fin=self.franjas[1][1],
        )
        self.sesion_2 = Sesion.objects.create(
            conferencia=self.vigente,
            linea_tematica=self.linea,
            sala=self.sala_2,
            titulo="Sesión B",
            fecha=self.dia_1,
            hora_inicio=self.franjas[0][0],
            hora_fin=self.franjas[1][1],
        )

        self.p1 = Presentacion.objects.create(
            sesion=self.sesion_1, articulo=self.art_1, sala=self.sala_1,
            fecha=self.dia_1, hora_inicio=self.franjas[0][0], hora_fin=self.franjas[0][1],
            orden=1,
        )
        self.p2 = Presentacion.objects.create(
            sesion=self.sesion_1, articulo=self.art_2, sala=self.sala_1,
            fecha=self.dia_1, hora_inicio=self.franjas[1][0], hora_fin=self.franjas[1][1],
            orden=2,
        )
        self.p3 = Presentacion.objects.create(
            sesion=self.sesion_2, articulo=self.art_3, sala=self.sala_2,
            fecha=self.dia_1, hora_inicio=self.franjas[1][0], hora_fin=self.franjas[1][1],
            orden=1,
        )

    def url_sesion(self, sesion_id):
        return reverse("agenda:sesion-detalle", args=[sesion_id])

    def url_presentacion(self, presentacion_id):
        return reverse("agenda:presentacion-detalle", args=[presentacion_id])
    def test_autor_y_admin_reciben_403_y_sin_token_401(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(
            self.client.patch(self.url_presentacion(self.p1.id), {}, format="json").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client.patch(self.url_sesion(self.sesion_1.id), {}, format="json").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        for usuario in (self.autor_1, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(
                    self.client.patch(
                        self.url_presentacion(self.p1.id), {"sala": self.sala_2.id}, format="json"
                    ).status_code,
                    status.HTTP_403_FORBIDDEN,
                )
                self.assertEqual(
                    self.client.patch(
                        self.url_sesion(self.sesion_1.id), {"sala": self.sala_2.id}, format="json"
                    ).status_code,
                    status.HTTP_403_FORBIDDEN,
                )

    def test_multirol_respeta_x_rol_activo(self):
        self.client.force_authenticate(user=self.multirol)

        denegada = self.client.patch(
            self.url_presentacion(self.p1.id),
            {"sala": self.sala_2.id},
            format="json",
            HTTP_X_ROL_ACTIVO="AUTOR",
        )
        permitida = self.client.patch(
            self.url_presentacion(self.p1.id),
            {"sala": self.sala_2.id},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )

        self.assertEqual(denegada.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(permitida.status_code, status.HTTP_200_OK)

    def test_comite_edita_presentacion_con_patch_y_put(self):
        parcial = self.client.patch(
            self.url_presentacion(self.p2.id),
            {"hora_inicio": self.franjas[2][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(parcial.status_code, status.HTTP_200_OK)
        self.assertEqual(parcial.data["hora_fin"], self.franjas[2][1].strftime("%H:%M:%S"))

        completa = self.client.put(
            self.url_presentacion(self.p2.id),
            {
                "sala": self.sala_2.id,
                "fecha": self.dia_2.isoformat(),
                "hora_inicio": self.franjas[3][0].strftime("%H:%M"),
                "hora_fin": self.franjas[3][1].strftime("%H:%M"),
                "orden": 3,                               # read-only: lo decide el servidor
                "estado": Presentacion.Estado.PUBLICADA,  # read-only: debe ignorarse
                "articulo": self.art_3.id,                # read-only: debe ignorarse
            },
            format="json",
        )
        self.assertEqual(completa.status_code, status.HTTP_200_OK)
        self.p2.refresh_from_db()
        self.assertEqual(
            (
                self.p2.sala_id,
                self.p2.fecha,
                self.p2.hora_inicio,
                self.p2.hora_fin,
                self.p2.orden,
                self.p2.estado,
                self.p2.articulo_id,
            ),
            (
                self.sala_2.id,
                self.dia_2,
                self.franjas[3][0],
                self.franjas[3][1],
                1,  # es la única ponencia de su nueva sesión
                Presentacion.Estado.BORRADOR,
                self.art_2.id,
            ),
        )

    def test_comite_edita_sesion_desplazando_sus_presentaciones(self):
        self.p3.hora_inicio = self.franjas[0][0]
        self.p3.hora_fin = self.franjas[0][1]
        self.p3.save(update_fields=["hora_inicio", "hora_fin"])
        adelante = self.client.patch(
            self.url_sesion(self.sesion_1.id),
            {"hora_inicio": self.franjas[1][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(adelante.status_code, status.HTTP_200_OK)
        self.p1.refresh_from_db()
        self.p2.refresh_from_db()
        self.assertEqual(
            (self.p1.hora_inicio, self.p2.hora_inicio),
            (self.franjas[1][0], self.franjas[2][0]),
        )

        atras = self.client.patch(
            self.url_sesion(self.sesion_1.id),
            {"fecha": self.dia_2.isoformat(), "hora_inicio": self.franjas[0][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(atras.status_code, status.HTTP_200_OK)
        self.p1.refresh_from_db()
        self.p2.refresh_from_db()
        self.assertEqual(
            (self.p1.fecha, self.p1.hora_inicio, self.p2.fecha, self.p2.hora_inicio),
            (self.dia_2, self.franjas[0][0], self.dia_2, self.franjas[1][0]),
        )

    def test_editar_solo_titulo_de_sesion_no_choca_consigo_misma(self):
        respuesta = self.client.patch(
            self.url_sesion(self.sesion_1.id),
            {"titulo": "Sesión IA Renombrada"},
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.sesion_1.refresh_from_db()
        self.assertEqual(self.sesion_1.titulo, "Sesión IA Renombrada")

    def test_choque_de_sala_y_bloque_en_presentacion_devuelve_400(self):
        respuesta = self.client.patch(
            self.url_presentacion(self.p2.id),
            {"hora_inicio": self.franjas[0][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Choque de sala", str(respuesta.data["detail"]))

        Presentacion.objects.filter(pk=self.p1.pk).update(
            hora_inicio=time(8, 10), hora_fin=time(8, 30)
        )
        parcial = self.client.patch(
            self.url_presentacion(self.p2.id),
            {"hora_inicio": self.franjas[1][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(parcial.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Choque de sala", str(parcial.data["detail"]))

    def test_choque_de_autor_responsable_en_salas_paralelas_devuelve_400(self):
        art_mismo_autor = crear_articulo(
            self.vigente, self.linea, self.autor_1, "Segundo del autor 1"
        )
        p_paralela = Presentacion.objects.create(
            sesion=self.sesion_2, articulo=art_mismo_autor, sala=self.sala_2,
            fecha=self.dia_2, hora_inicio=self.franjas[0][0], hora_fin=self.franjas[0][1],
            orden=2,
        )

        respuesta = self.client.patch(
            self.url_presentacion(p_paralela.id),
            {"fecha": self.dia_1.isoformat(), "hora_inicio": self.franjas[0][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Choque de ponente", str(respuesta.data["detail"]))

    def test_choque_de_coautor_sin_importar_mayusculas_devuelve_400(self):
        respuesta = self.client.patch(
            self.url_presentacion(self.p3.id),
            {"hora_inicio": self.franjas[0][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("maria@univalle.edu.co", str(respuesta.data["detail"]))

    def test_choque_al_mover_sesion_no_deja_cambios_parciales(self):
        respuesta = self.client.patch(
            self.url_sesion(self.sesion_1.id),
            {"sala": self.sala_2.id},
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.sesion_1.refresh_from_db()
        self.p1.refresh_from_db()
        self.assertEqual(self.sesion_1.sala_id, self.sala_1.id)
        self.assertEqual(self.p1.sala_id, self.sala_1.id)

    def test_choque_de_ponente_al_mover_sesion_devuelve_400(self):
        self.sesion_2.fecha = self.dia_2
        self.sesion_2.save(update_fields=["fecha"])
        self.p3.fecha = self.dia_2
        self.p3.save(update_fields=["fecha"])

        respuesta = self.client.patch(
            self.url_sesion(self.sesion_1.id),
            {"fecha": self.dia_2.isoformat(), "hora_inicio": self.franjas[1][0].strftime("%H:%M")},
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Choque de ponente", str(respuesta.data["detail"]))
        self.sesion_1.refresh_from_db()
        self.assertEqual(self.sesion_1.fecha, self.dia_1)

    def test_dia_invalido_almuerzo_franja_y_sala_de_otra_edicion_devuelven_400(self):
        sabado = self.dia_1 + timedelta(days=(5 - self.dia_1.weekday()))
        casos = [
            ("fin_de_semana", {"fecha": sabado.isoformat()}),
            ("almuerzo", {"hora_inicio": "12:00", "hora_fin": "12:20"}),
            ("sala_otra_edicion", {"sala": self.sala_pasada.id}),
            ("franja_inexistente", {"hora_inicio": "08:10", "hora_fin": "08:30"}),
        ]
        for nombre, payload in casos:
            with self.subTest(caso=nombre):
                respuesta = self.client.patch(
                    self.url_presentacion(self.p2.id), payload, format="json"
                )
                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    def test_sesion_no_puede_encogerse_dejando_presentaciones_fuera(self):
        respuesta = self.client.patch(
            self.url_sesion(self.sesion_1.id),
            {
                "hora_inicio": self.franjas[0][0].strftime("%H:%M"),
                "hora_fin": self.franjas[0][1].strftime("%H:%M"),
            },
            format="json",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("no caben", str(respuesta.data["detail"]))
    # ----------------------------------- La ponencia queda dentro de su sesión
    def presentacion_dentro_de_su_sesion(self, presentacion):
        """La ponencia comparte sala y día con su sesión y cae dentro de su bloque."""
        presentacion.refresh_from_db()
        sesion = presentacion.sesion
        return (
            presentacion.sala_id == sesion.sala_id
            and presentacion.fecha == sesion.fecha
            and sesion.hora_inicio <= presentacion.hora_inicio
            and presentacion.hora_fin <= sesion.hora_fin
        )

    def mover(self, presentacion, sala, fecha, franja):
        """Atajo: PATCH de la presentación a la sala, el día y la franja indicados."""
        return self.client.patch(
            self.url_presentacion(presentacion.id),
            {"sala": sala.id, "fecha": fecha.isoformat(), "hora_inicio": franja[0].strftime("%H:%M")},
            format="json",
        )

    def test_mover_a_una_sala_con_sesion_la_pasa_a_esa_sesion(self):
        respuesta = self.mover(self.p2, self.sala_2, self.dia_1, self.franjas[0])

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["sesion"], self.sesion_2.id)
        self.assertTrue(self.presentacion_dentro_de_su_sesion(self.p2))
        # El orden en la sesión de destino sigue la hora: p2 (franja 0) y p3 (franja 1).
        self.p3.refresh_from_db()
        self.assertEqual((self.p2.orden, self.p3.orden), (1, 2))

    def test_mover_justo_despues_de_la_sesion_la_amplia(self):
        respuesta = self.mover(self.p2, self.sala_1, self.dia_1, self.franjas[2])

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.sesion_1.refresh_from_db()
        self.assertEqual(self.sesion_1.hora_fin, self.franjas[2][1])
        self.assertTrue(self.presentacion_dentro_de_su_sesion(self.p2))

    def test_una_sesion_contigua_de_otra_linea_no_se_amplia(self):
        otra_linea = LineaTematica.objects.exclude(pk=self.linea.pk).first()
        Articulo.objects.filter(pk=self.art_2.pk).update(linea_tematica=otra_linea)

        respuesta = self.mover(self.p2, self.sala_1, self.dia_1, self.franjas[2])

        self.sesion_1.refresh_from_db()
        self.assertEqual(self.sesion_1.hora_fin, self.franjas[1][1])
        self.assertNotEqual(respuesta.data["sesion"], self.sesion_1.id)
        self.assertEqual(Sesion.objects.get(pk=respuesta.data["sesion"]).linea_tematica, otra_linea)

    def test_mover_a_un_bloque_sin_sesion_crea_una_con_su_estado(self):
        Presentacion.objects.filter(pk=self.p2.pk).update(estado=Presentacion.Estado.PUBLICADA)

        respuesta = self.mover(self.p2, self.sala_2, self.dia_2, self.franjas[3])

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        nueva = Sesion.objects.get(pk=respuesta.data["sesion"])
        self.assertEqual(
            (nueva.sala_id, nueva.fecha, nueva.linea_tematica_id, nueva.estado),
            (self.sala_2.id, self.dia_2, self.art_2.linea_tematica_id, Sesion.Estado.PUBLICADA),
        )
        self.assertTrue(self.presentacion_dentro_de_su_sesion(self.p2))
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.orden, 1)  # la sesión de origen se renumera

    def test_la_sesion_que_queda_vacia_se_elimina(self):
        respuesta = self.mover(self.p3, self.sala_1, self.dia_1, self.franjas[2])

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertFalse(Sesion.objects.filter(pk=self.sesion_2.pk).exists())
        self.assertTrue(self.presentacion_dentro_de_su_sesion(self.p3))

    def test_no_se_reprograma_en_un_bloque_que_ya_empezo(self):
        """Durante el evento: lo que ya empezó no se puede usar como destino."""
        despues = timezone.make_aware(datetime.combine(self.dia_2, time(12, 0)))

        with patch("agenda.services.edicion_agenda_service.timezone.now", return_value=despues):
            ponencia = self.mover(self.p2, self.sala_1, self.dia_2, self.franjas[0])
            sesion = self.client.patch(
                self.url_sesion(self.sesion_2.id), {"fecha": self.dia_2.isoformat()}, format="json"
            )
            solo_titulo = self.client.patch(
                self.url_sesion(self.sesion_1.id), {"titulo": "Sesión renombrada"}, format="json"
            )

        self.assertEqual(ponencia.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("ya empezó", str(ponencia.data["detail"]))
        self.assertEqual(sesion.status_code, status.HTTP_400_BAD_REQUEST)
        # Cambiar solo el título no mueve nada: se permite aunque el bloque ya pasó.
        self.assertEqual(solo_titulo.status_code, status.HTTP_200_OK)

    # ----------------------------------------------- HTTP y base de datos
    def test_sin_delete_y_404_para_inexistente(self):
        self.assertEqual(
            self.client.delete(self.url_presentacion(self.p1.id)).status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )
        self.assertEqual(
            self.client.delete(self.url_sesion(self.sesion_1.id)).status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )
        self.assertEqual(
            self.client.get(self.url_presentacion(99999)).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(self.url_sesion(99999)).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_base_de_datos_rechaza_choque_sala_horario_invertido_y_orden_cero(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Presentacion.objects.create(
                sesion=self.sesion_1,
                articulo=crear_articulo(self.vigente, self.linea, self.autor_2, "Duplicado"),
                sala=self.sala_1,
                fecha=self.dia_1,
                hora_inicio=self.franjas[0][0],
                hora_fin=self.franjas[0][1],
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Presentacion.objects.create(
                sesion=self.sesion_1,
                articulo=crear_articulo(self.vigente, self.linea, self.autor_3, "Invertido"),
                sala=self.sala_2,
                fecha=self.dia_2,
                hora_inicio=time(10, 0),
                hora_fin=time(9, 0),
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Presentacion.objects.create(
                sesion=self.sesion_1,
                articulo=crear_articulo(self.vigente, self.linea, self.autor_3, "Orden 0"),
                sala=self.sala_2,
                fecha=self.dia_2,
                hora_inicio=time(10, 0),
                hora_fin=time(10, 20),
                orden=0,
            )