"""
Pruebas del cierre de artículos como NO_SELECCIONADO (HU-34).

Endpoint: POST /api/revisiones/evaluar-no-seleccionados/
Comando:  python manage.py cerrar_plazos

Cubren los casos de prueba de QA:
  - CP-31a (HU-34.3a): 2 avales en contra -> NO_SELECCIONADO al instante,
    con la traza en el historial y el motivo visible en los listados.
  - CP-31b (HU-34.3b): plazo de corrección vencido sin entrega -> NO_SELECCIONADO.
Y además:
  - plazo de versión final vencido sin entrega; con la entrega hecha no se
    cierra; el instante exacto del límite todavía cuenta como dentro del plazo;
  - los demás estados no se tocan; también cierra ediciones anteriores;
  - ejecutarlo dos veces no repite nada; la regla se revisa otra vez con la
    fila bloqueada;
  - el comando deja el historial SIN usuario (lo hizo el sistema);
  - un NO_SELECCIONADO ya no recibe entregas ni avales (criterio 3);
  - permisos del endpoint (401 y 403).
"""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, HistorialEstado, VersionArticulo
from articulos.test_version_corregida import archivo_pdf
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol

from . import aval as motor
from .models import Aval
from .no_seleccionado import cerrar_plazos_vencidos
from .test_asignacion_automatica import crear_conferencia, crear_usuario
from .test_aval_presentacion import crear_articulo_aprobado

POSTULADO, EN_REVISION, APROBADO, RECHAZADO = (
    Articulo.Estado.POSTULADO, Articulo.Estado.EN_REVISION,
    Articulo.Estado.APROBADO, Articulo.Estado.RECHAZADO,
)
CON_AVAL_PRESENTACION = Articulo.Estado.CON_AVAL_PRESENTACION
CON_AVAL_PUBLICACION = Articulo.Estado.CON_AVAL_PUBLICACION
NO_SELECCIONADO = Articulo.Estado.NO_SELECCIONADO


class CierreNoSeleccionadoTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        cls.jurados = [crear_usuario(f"jurado{n}@ejemplo.com", Rol.Nombre.COMITE) for n in (1, 2, 3)]
        cls.url = reverse("revisiones:evaluar-no-seleccionados")

    def setUp(self):
        self.conferencia = crear_conferencia()  # todos los plazos de corrección y final abiertos

    # ------------------------------------------------------------- Ayudas
    def crear_articulo(self, estado, *entregas, conferencia=None):
        """Artículo en el estado indicado, con las versiones (tipos) que ya entregó."""
        articulo = Articulo.objects.create(
            conferencia=conferencia or self.conferencia,
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=self.autor, titulo=f"Artículo {estado}",
            resumen="Resumen.", palabras_clave="redes", estado=estado,
        )
        for numero, tipo in enumerate(entregas, start=1):
            extra = (
                {"ruta_copyright": f"articulos/{articulo.id}/c.pdf", "tamano_copyright_bytes": 10}
                if tipo == VersionArticulo.Tipo.FINAL else {}
            )
            VersionArticulo.objects.create(
                articulo=articulo, tipo=tipo, numero=numero,
                ruta_pdf=f"articulos/{articulo.id}/v{numero}.pdf", **extra,
            )
        return articulo

    def vencer(self, *, correccion=False, version_final=False):
        """Pone en el pasado los plazos indicados (respetando el orden de las etapas)."""
        ahora = timezone.now()
        cambios = {"limite_postulacion": ahora - timedelta(days=4), "limite_revision": ahora - timedelta(days=3)}
        if correccion or version_final:
            cambios["limite_correccion"] = ahora - timedelta(days=2)
        if version_final:
            cambios["limite_version_final"] = ahora - timedelta(minutes=5)
        Conferencia.objects.filter(pk=self.conferencia.pk).update(**cambios)
        self.conferencia.refresh_from_db()

    def ejecutar(self, usuario=None):
        self.client.force_authenticate(user=usuario or self.comite)
        return self.client.post(self.url, format="json")

    def estado(self, articulo):
        articulo.refresh_from_db()
        return articulo.estado

    # ------------------------------- CP-31b: plazo vencido sin entrega (a)
    def test_cp31b_aprobado_sin_correccion_con_el_plazo_vencido_pasa_a_no_seleccionado(self):
        articulo = self.crear_articulo(APROBADO, VersionArticulo.Tipo.INICIAL)
        self.vencer(correccion=True)

        respuesta = self.ejecutar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(self.estado(articulo), NO_SELECCIONADO)
        limite = timezone.localtime(self.conferencia.limite_correccion)
        motivo = (
            f"No seleccionado: venció el plazo de corrección ({limite:%d/%m/%Y %H:%M}) "
            f"sin entregar la versión corregida (HU-34)."
        )
        self.assertEqual(
            respuesta.data,
            {"candidatos": 1, "no_seleccionados": [{
                "id": articulo.id, "titulo": articulo.titulo,
                "estado_anterior": "APROBADO", "motivo": motivo,
            }]},
        )
        # Criterio 2: la traza, con quién lo pidió y el motivo.
        fila = HistorialEstado.objects.get(articulo=articulo)
        self.assertEqual(
            (fila.estado_anterior, fila.estado_nuevo, fila.usuario, fila.observacion),
            ("APROBADO", "NO_SELECCIONADO", self.comite, motivo),
        )

    def test_sin_version_final_con_el_plazo_vencido_pasa_a_no_seleccionado(self):
        articulo = self.crear_articulo(CON_AVAL_PRESENTACION, VersionArticulo.Tipo.CORRECCION)
        self.vencer(version_final=True)

        self.ejecutar()

        self.assertEqual(self.estado(articulo), NO_SELECCIONADO)
        self.assertIn(
            "venció el plazo de versión final",
            HistorialEstado.objects.get(articulo=articulo).observacion,
        )
        self.assertIn(
            "sin entregar la versión final y el copyright",
            HistorialEstado.objects.get(articulo=articulo).observacion,
        )

    def test_con_la_entrega_hecha_no_se_cierra(self):
        corregido = self.crear_articulo(APROBADO, VersionArticulo.Tipo.CORRECCION)
        con_final = self.crear_articulo(
            CON_AVAL_PRESENTACION, VersionArticulo.Tipo.CORRECCION, VersionArticulo.Tipo.FINAL
        )
        self.vencer(version_final=True)

        respuesta = self.ejecutar()

        self.assertEqual(respuesta.data, {"candidatos": 0, "no_seleccionados": []})
        self.assertEqual((self.estado(corregido), self.estado(con_final)), (APROBADO, CON_AVAL_PRESENTACION))

    def test_con_el_plazo_abierto_o_en_el_instante_exacto_no_se_cierra(self):
        articulo = self.crear_articulo(APROBADO)

        self.assertEqual(cerrar_plazos_vencidos()["candidatos"], 0)  # plazo abierto
        en_el_limite = cerrar_plazos_vencidos(ahora=self.conferencia.limite_correccion)
        un_segundo_despues = cerrar_plazos_vencidos(
            ahora=self.conferencia.limite_correccion + timedelta(seconds=1)
        )

        self.assertEqual(en_el_limite["no_seleccionados"], [])
        self.assertEqual(len(un_segundo_despues["no_seleccionados"]), 1)
        self.assertEqual(self.estado(articulo), NO_SELECCIONADO)

    def test_la_revision_dentro_del_bloqueo_tambien_respeta_el_instante_exacto(self):
        articulo = self.crear_articulo(APROBADO)

        with patch("revisiones.no_seleccionado.ids_candidatos", return_value=[articulo.id]):
            resultado = cerrar_plazos_vencidos(ahora=self.conferencia.limite_correccion)

        self.assertEqual(resultado["no_seleccionados"], [])
        self.assertEqual(self.estado(articulo), APROBADO)
    def test_los_demas_estados_no_se_tocan(self):
        otros = [self.crear_articulo(estado) for estado in (POSTULADO, EN_REVISION, RECHAZADO, CON_AVAL_PUBLICACION)]
        self.vencer(version_final=True)

        self.ejecutar()

        self.assertEqual(
            [self.estado(articulo) for articulo in otros],
            [POSTULADO, EN_REVISION, RECHAZADO, CON_AVAL_PUBLICACION],
        )
        self.assertFalse(HistorialEstado.objects.exists())

    def test_tambien_cierra_articulos_de_ediciones_anteriores(self):
        ahora = timezone.now()
        hoy = timezone.localdate()
        anterior = Conferencia.objects.create(
            nombre="Nexo 2026",
            limite_postulacion=ahora - timedelta(days=200),
            limite_revision=ahora - timedelta(days=180),
            limite_correccion=ahora - timedelta(days=160),
            limite_version_final=ahora - timedelta(days=150),
            fecha_inicio_evento=hoy - timedelta(days=140),
            fecha_fin_evento=hoy - timedelta(days=138),
        )
        articulo = self.crear_articulo(APROBADO, conferencia=anterior)

        self.ejecutar()

        self.assertEqual(self.estado(articulo), NO_SELECCIONADO)

    def test_ejecutarlo_dos_veces_no_repite_el_cierre(self):
        articulo = self.crear_articulo(APROBADO)
        self.vencer(correccion=True)

        self.ejecutar()
        segunda = self.ejecutar()

        self.assertEqual(segunda.data, {"candidatos": 0, "no_seleccionados": []})
        self.assertEqual(HistorialEstado.objects.filter(articulo=articulo).count(), 1)

    def test_si_el_autor_entrego_justo_antes_del_bloqueo_no_se_cierra(self):
        # La consulta de candidatos lo incluyó, pero al bloquear la fila ya tiene
        # su versión corregida: la regla se revisa otra vez y no se cierra.
        articulo = self.crear_articulo(APROBADO, VersionArticulo.Tipo.CORRECCION)
        self.vencer(correccion=True)

        with patch("revisiones.no_seleccionado.ids_candidatos", return_value=[articulo.id]):
            resultado = cerrar_plazos_vencidos()

        self.assertEqual(resultado, {"candidatos": 1, "no_seleccionados": []})
        self.assertEqual(self.estado(articulo), APROBADO)

    # ---------------------------------------------------------- El comando
    def test_el_comando_cierra_sin_usuario_e_informa_cada_articulo(self):
        articulo = self.crear_articulo(APROBADO)
        self.vencer(correccion=True)
        salida = StringIO()

        call_command("cerrar_plazos", stdout=salida)

        self.assertEqual(self.estado(articulo), NO_SELECCIONADO)
        self.assertIsNone(HistorialEstado.objects.get(articulo=articulo).usuario)  # lo hizo el sistema
        self.assertIn(f"#{articulo.id} {articulo.titulo}: No seleccionado", salida.getvalue())
        self.assertIn("1 artículo(s) pasaron a NO_SELECCIONADO de 1 con el plazo vencido.", salida.getvalue())

    # ---------------------------------- Criterio 3: un estado final
    def test_un_no_seleccionado_ya_no_recibe_entregas_ni_avales(self):
        articulo = crear_articulo_aprobado(self.conferencia, self.autor, self.jurados, con_correccion=False)
        self.vencer(correccion=True)
        self.ejecutar()

        self.client.force_authenticate(user=self.autor)
        correccion = self.client.post(
            reverse("articulos:version-corregida", args=[articulo.id]),
            {"archivo": archivo_pdf()}, format="multipart",
        )
        self.client.force_authenticate(user=self.jurados[0])
        aval = self.client.post(
            reverse("articulos:aval-presentacion", args=[articulo.id]),
            {"decision": "OTORGADO", "comentarios": "Bien."}, format="json",
        )

        self.assertEqual((correccion.status_code, aval.status_code), (400, 400))
        self.assertIn("NO SELECCIONADO", correccion.data["detail"])
        self.assertIn("NO SELECCIONADO", aval.data["detail"])

    # ------------------------------- CP-31a: 2 avales en contra (b)
    def test_cp31a_dos_avales_en_contra_lo_cierran_al_instante(self):
        articulo = crear_articulo_aprobado(self.conferencia, self.autor, self.jurados)
        datos = {"decision": Aval.Decision.DENEGADO, "comentarios": "No atendió las observaciones."}

        motor.registrar_aval(articulo.id, self.jurados[0], Aval.Tipo.PRESENTACION, datos)
        motor.registrar_aval(articulo.id, self.jurados[1], Aval.Tipo.PRESENTACION, datos)

        # Sin ejecutar el cierre: el motor de avales ya lo dejó NO_SELECCIONADO.
        self.assertEqual(self.estado(articulo), NO_SELECCIONADO)
        fila = HistorialEstado.objects.get(articulo=articulo)
        self.assertEqual((fila.estado_anterior, fila.usuario), ("APROBADO", self.jurados[1]))
        self.assertIn("2 de 3 jurados negaron el aval de presentación", fila.observacion)

    # ------------------------- HU-34.2a: el motivo para el badge y su tooltip
    def test_los_listados_y_la_ficha_muestran_el_motivo(self):
        cerrado = self.crear_articulo(APROBADO)
        vigente = self.crear_articulo(CON_AVAL_PRESENTACION, VersionArticulo.Tipo.FINAL)
        self.vencer(correccion=True)
        self.ejecutar()
        motivo = HistorialEstado.objects.get(articulo=cerrado).observacion

        self.client.force_authenticate(user=self.autor)
        mis_articulos = self.client.get(reverse("articulos:mis-articulos")).data["results"]
        ficha = self.client.get(reverse("articulos:detalle", args=[cerrado.id])).data
        self.client.force_authenticate(user=self.comite)
        catalogo = self.client.get(reverse("articulos:lista")).data["results"]

        for listado in (mis_articulos, catalogo):
            motivos = {fila["id"]: fila["motivo_no_seleccionado"] for fila in listado}
            self.assertEqual(motivos, {cerrado.id: motivo, vigente.id: None})
        self.assertEqual(ficha["motivo_no_seleccionado"], motivo)

    def test_el_motivo_no_hace_una_consulta_por_fila(self):
        for _ in range(3):
            self.crear_articulo(APROBADO)
        self.vencer(correccion=True)
        self.ejecutar()

        # 3 consultas, sin importar cuántas filas haya: los roles del usuario,
        # el conteo de la paginación y la página con el motivo incluido.
        for usuario, ruta in ((self.autor, "articulos:mis-articulos"), (self.comite, "articulos:lista")):
            with self.subTest(ruta=ruta):
                self.client.force_authenticate(user=usuario)
                with self.assertNumQueries(3):
                    self.client.get(reverse(ruta))

    # ------------------------------------------------------------- Permisos
    def test_sin_token_responde_401(self):
        self.assertEqual(self.client.post(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_solo_el_comite_puede_ejecutarlo(self):
        self.crear_articulo(APROBADO)
        self.vencer(correccion=True)

        for usuario in (self.autor, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.assertEqual(self.ejecutar(usuario).status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(HistorialEstado.objects.exists())