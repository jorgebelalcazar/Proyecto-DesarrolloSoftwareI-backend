"""
Pruebas de los comandos de la demo (HU-44): sembrar_demo y limpiar_datos_prueba.

Corren con SQLite y con Supabase Storage simulado: no suben archivos reales.
Comprueban que la demo deja cada artículo en el estado que necesita el video
y que la limpieza borra los datos de prueba sin tocar las cuentas conservadas.
"""

from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from articulos.models import Articulo, AutorArticulo, VersionArticulo
from conferencias.models import Conferencia
from core.datos_demo import CLAVE_DEMO
from revisiones.models import Revision
from usuarios.models import Rol, Usuario, UsuarioRol

CORREO = "equipo.nexo@gmail.com"


class DemoTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            CORREO, "ClaveSegura123", nombres="Jorge", apellidos="Admin",
            afiliacion="Univalle", pais="Colombia",
        )
        for rol in (Rol.Nombre.ADMIN, Rol.Nombre.COMITE, Rol.Nombre.AUTOR):
            UsuarioRol.objects.create(usuario=self.admin, rol=Rol.objects.get(nombre=rol))
        self.bucket = MagicMock()
        parche = patch("articulos.almacenamiento._bucket", return_value=self.bucket)
        parche.start()
        self.addCleanup(parche.stop)

    def sembrar(self):
        salida = StringIO()
        call_command("sembrar_demo", correo=CORREO, si=True, stdout=salida)
        return salida.getvalue()

    def estado(self, titulo_inicio):
        return Articulo.objects.get(titulo__startswith=titulo_inicio).estado

    def test_deja_cada_articulo_en_el_estado_del_video(self):
        salida = self.sembrar()

        self.assertEqual(self.estado("Detección temprana"), Articulo.Estado.CON_AVAL_PUBLICACION)
        self.assertEqual(self.estado("Arquitectura de microservicios"), Articulo.Estado.CON_AVAL_PUBLICACION)
        self.assertEqual(self.estado("Gamificación"), Articulo.Estado.CON_AVAL_PRESENTACION)
        self.assertEqual(self.estado("Monitoreo de redes"), Articulo.Estado.CON_AVAL_PRESENTACION)
        self.assertEqual(self.estado("Pruebas automatizadas"), Articulo.Estado.APROBADO)
        self.assertEqual(self.estado("Asistente conversacional"), Articulo.Estado.EN_REVISION)
        self.assertEqual(self.estado("Sistema de recomendación"), Articulo.Estado.RECHAZADO)
        self.assertEqual(self.estado("Laboratorios virtuales"), Articulo.Estado.EN_REVISION)
        self.assertIn("LISTO", salida)

    def test_a6_queda_con_dos_de_tres_y_el_resumen_dice_quien_falta(self):
        salida = self.sembrar()

        a6 = Articulo.objects.get(titulo__startswith="Asistente conversacional")
        estados = list(Revision.objects.filter(articulo=a6).values_list("estado", flat=True))
        self.assertEqual(sorted(estados), ["COMPLETADA", "COMPLETADA", "PENDIENTE"])
        pendiente = Revision.objects.get(articulo=a6, estado="PENDIENTE").revisor
        self.assertIn(f"la hace: {pendiente.nombres}", salida)

    def test_usuarios_con_alias_clave_y_coautores_reales(self):
        self.sembrar()

        laura = Usuario.objects.get(correo="equipo.nexo+laura@gmail.com")
        self.assertTrue(laura.check_password(CLAVE_DEMO))
        self.assertTrue(laura.tiene_rol(Rol.Nombre.COMITE) and laura.tiene_rol(Rol.Nombre.AUTOR))
        self.assertTrue(AutorArticulo.objects.filter(correo="paula.castro@correounivalle.edu.co").exists())
        self.assertFalse(AutorArticulo.objects.filter(afiliacion="Por definir").exists())
        # Laura firma A8: nunca es su jurado (conflicto de interés).
        a8 = Articulo.objects.get(titulo__startswith="Laboratorios virtuales")
        self.assertFalse(Revision.objects.filter(articulo=a8, revisor=laura).exists())

    def test_deja_la_postulacion_abierta_para_el_video_y_sube_los_pdf(self):
        self.sembrar()

        conferencia = Conferencia.objects.vigente()
        self.assertTrue(conferencia.postulacion_abierta())
        self.assertEqual(conferencia.fecha_inicio_evento.weekday(), 0)  # lunes
        self.assertGreater(conferencia.fecha_inicio_evento, timezone.localdate())
        # 8 iniciales + 4 corregidas + 2 finales; cada final sube también la cesión.
        self.assertEqual(VersionArticulo.objects.count(), 14)
        self.assertEqual(self.bucket.upload.call_count, 16)

    def test_no_se_repite_si_ya_existen_los_usuarios_de_la_demo(self):
        self.sembrar()

        with self.assertRaisesMessage(CommandError, "limpiar_datos_prueba"):
            self.sembrar()

    def test_exige_un_administrador(self):
        with self.assertRaisesMessage(CommandError, "no existe o no tiene el rol ADMIN"):
            call_command("sembrar_demo", correo="nadie@gmail.com", si=True, stdout=StringIO())

    def test_limpiar_borra_todo_menos_las_cuentas_conservadas(self):
        self.sembrar()
        prueba = Usuario.objects.create_user(
            "prueba@correo.com", "ClaveSegura123", nombres="Prueba", apellidos="Vieja",
            afiliacion="X", pais="Colombia",
        )
        prueba.activo = False
        prueba.save()

        call_command("limpiar_datos_prueba", conservar=CORREO, si=True, stdout=StringIO())

        self.assertEqual(list(Usuario.objects.values_list("correo", flat=True)), [CORREO])
        self.assertEqual(Articulo.objects.count(), 0)
        self.assertEqual(Conferencia.objects.count(), 0)
        self.assertEqual(Revision.objects.count(), 0)
        # 16 archivos: 14 PDF de versiones + 2 cesiones de derechos.
        self.assertEqual(self.bucket.remove.call_count, 16)
        # Después de limpiar, la demo se puede cargar otra vez.
        self.sembrar()
        self.assertEqual(Articulo.objects.count(), 8)

    def test_limpiar_no_borra_nada_si_un_correo_a_conservar_no_existe(self):
        with self.assertRaisesMessage(CommandError, "No existen estos usuarios"):
            call_command("limpiar_datos_prueba", conservar="otro@gmail.com", si=True, stdout=StringIO())
        self.assertTrue(Usuario.objects.filter(correo=CORREO).exists())
