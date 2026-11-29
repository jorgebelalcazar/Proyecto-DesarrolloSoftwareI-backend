"""
Pruebas de la asignación automática de jurados (HU-25).

Endpoint: POST /api/revisiones/asignar-automatico/

Cubren los casos de prueba de QA:
  - CP-21a (HU-25.3a): cada artículo queda con 3 jurados, priorizando a los
    especialistas en su línea temática.
  - CP-21b (HU-25.3b): un miembro del Comité que firma el artículo (autor o
    coautor) nunca se asigna a su propio trabajo.
Y además: balanceo de carga, completar con no especialistas y su alerta,
artículos sin jurados suficientes, artículos ya asignados a mano (HU-26),
repetir la asignación sin duplicar, artículos sin PDF o deshabilitados,
plazos, permisos y trazabilidad en el historial.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, AutorArticulo, HistorialEstado, VersionArticulo
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Especialidad, Rol, Usuario

from .models import Revision
from .reglas import correos_en_conflicto, miembros_del_comite, tiene_conflicto

URL = reverse("revisiones:asignar-automatico")


def crear_usuario(correo, *roles, especialidades=(), activo=True):
    """Crea un usuario de prueba con sus roles y sus líneas de especialidad."""
    usuario = Usuario.objects.create_user(
        correo, "ClaveSegura123",
        nombres=correo.split("@")[0].capitalize(), apellidos="Prueba",
        afiliacion="Universidad del Valle", pais="Colombia",
    )
    for rol in roles:
        usuario.asignar_rol(rol)
    for linea in especialidades:
        Especialidad.objects.create(usuario=usuario, linea_tematica=linea)
    if not activo:
        usuario.activo = False
        usuario.save()
    return usuario


def crear_conferencia(postulacion_dias=-1, revision_dias=15):
    """Edición vigente; por defecto la postulación ya cerró y la revisión sigue abierta."""
    ahora = timezone.now()
    hoy = timezone.localdate()
    return Conferencia.objects.create(
        nombre="Nexo 2027",
        limite_postulacion=ahora + timedelta(days=postulacion_dias),
        limite_revision=ahora + timedelta(days=revision_dias),
        limite_correccion=ahora + timedelta(days=30),
        limite_version_final=ahora + timedelta(days=45),
        fecha_inicio_evento=hoy + timedelta(days=60),
        fecha_fin_evento=hoy + timedelta(days=62),
    )


class AsignacionAutomaticaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.si = LineaTematica.objects.get(nombre="Sistemas Inteligentes")
        cls.ss = LineaTematica.objects.get(nombre="Sistemas de Software")
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        # Quien ejecuta la asignación (sin especialidades: no debe ser elegido
        # antes que los especialistas).
        cls.coordinador = crear_usuario("coordinador@ejemplo.com", Rol.Nombre.COMITE)
        # 4 especialistas en Sistemas Inteligentes y 2 en Sistemas de Software.
        cls.esp_si = [
            crear_usuario(f"si{n}@ejemplo.com", Rol.Nombre.COMITE, especialidades=[cls.si])
            for n in range(1, 5)
        ]
        cls.esp_ss = [
            crear_usuario(f"ss{n}@ejemplo.com", Rol.Nombre.COMITE, especialidades=[cls.ss])
            for n in range(1, 3)
        ]

    def setUp(self):
        self.conferencia = crear_conferencia()
        self.client.force_authenticate(user=self.coordinador)

    # ------------------------------------------------------------- Ayudas
    def crear_articulo(self, linea=None, autor=None, con_pdf=True, titulo="Artículo"):
        articulo = Articulo.objects.create(
            conferencia=self.conferencia, linea_tematica=linea or self.si,
            autor_responsable=autor or self.autor, titulo=titulo,
            resumen="Resumen.", palabras_clave="IA",
        )
        if con_pdf:
            VersionArticulo.objects.create(
                articulo=articulo, tipo=VersionArticulo.Tipo.INICIAL,
                numero=1, ruta_pdf=f"articulos/{articulo.id}/v1.pdf",
            )
        return articulo

    def asignar(self):
        return self.client.post(URL)

    def jurados_de(self, articulo):
        return set(articulo.revisiones.values_list("revisor_id", flat=True))

    # ------------------------------------- CP-21a: 3 jurados especialistas
    def test_cp21a_cada_articulo_recibe_3_jurados_especialistas(self):
        a1 = self.crear_articulo()
        a2 = self.crear_articulo()

        respuesta = self.asignar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        especialistas = {u.id for u in self.esp_si}
        for articulo in (a1, a2):
            jurados = self.jurados_de(articulo)
            self.assertEqual(len(jurados), 3)
            self.assertTrue(jurados <= especialistas)
        self.assertEqual(respuesta.data["resumen"]["articulos_asignados"], 2)
        self.assertEqual(respuesta.data["alertas"], [])

    def test_articulo_pasa_a_en_revision_y_queda_en_el_historial(self):
        articulo = self.crear_articulo()

        self.asignar()

        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.EN_REVISION)
        fila = HistorialEstado.objects.get(articulo=articulo)
        self.assertEqual(fila.estado_anterior, "POSTULADO")
        self.assertEqual(fila.estado_nuevo, "EN_REVISION")
        self.assertEqual(fila.usuario, self.coordinador)

    def test_revisiones_nacen_pendientes_con_quien_las_asigno(self):
        articulo = self.crear_articulo()

        self.asignar()

        for revision in articulo.revisiones.all():
            self.assertEqual(revision.estado, Revision.Estado.PENDIENTE)
            self.assertEqual(revision.asignado_por, self.coordinador)

    # ------------------------------------------------ Balanceo de carga
    def test_reparte_la_carga_entre_los_especialistas(self):
        for _ in range(4):
            self.crear_articulo()

        self.asignar()

        # 4 artículos x 3 jurados = 12 revisiones entre 4 especialistas: 3 cada uno.
        cargas = [Revision.objects.filter(revisor=u).count() for u in self.esp_si]
        self.assertEqual(cargas, [3, 3, 3, 3])

    def test_tiene_en_cuenta_la_carga_que_ya_traia_cada_jurado(self):
        anterior = self.crear_articulo(titulo="Ya asignado")
        Revision.objects.create(articulo=anterior, revisor=self.esp_si[0])
        anterior.estado = Articulo.Estado.EN_REVISION
        anterior.save()
        nuevo = self.crear_articulo()

        self.asignar()

        # si1 ya tenía una revisión pendiente: se eligen los otros tres.
        self.assertEqual(self.jurados_de(nuevo), {u.id for u in self.esp_si[1:]})

    # -------------------------------------- CP-21b: conflicto de interés
    def test_cp21b_no_asigna_al_coautor_aunque_sea_especialista(self):
        articulo = self.crear_articulo()
        AutorArticulo.objects.create(
            articulo=articulo, nombre_completo="Si1 Prueba", afiliacion="Univalle",
            correo="SI1@Ejemplo.com", orden=1,  # mismo correo, otras mayúsculas
        )

        self.asignar()

        jurados = self.jurados_de(articulo)
        self.assertNotIn(self.esp_si[0].id, jurados)
        self.assertEqual(jurados, {u.id for u in self.esp_si[1:]})

    def test_cp21b_no_asigna_al_autor_responsable_del_comite(self):
        articulo = self.crear_articulo(autor=self.esp_si[0])

        self.asignar()

        self.assertNotIn(self.esp_si[0].id, self.jurados_de(articulo))
        self.assertEqual(len(self.jurados_de(articulo)), 3)

    # ------------------------------ Faltan especialistas o faltan jurados
    def test_completa_con_no_especialistas_y_genera_alerta(self):
        articulo = self.crear_articulo(linea=self.ss)  # solo hay 2 especialistas en SS

        respuesta = self.asignar()

        jurados = self.jurados_de(articulo)
        self.assertEqual(len(jurados), 3)
        self.assertTrue({u.id for u in self.esp_ss} <= jurados)
        self.assertEqual(len(respuesta.data["alertas"]), 1)
        self.assertIn("solo 2 de 3", respuesta.data["alertas"][0])

    def test_sin_jurados_suficientes_no_hay_asignacion_parcial(self):
        # Se desactivan todos menos 2 miembros del Comité.
        Usuario.objects.exclude(pk__in=[self.esp_si[0].pk, self.esp_si[1].pk]).update(activo=False)
        articulo = self.crear_articulo()

        respuesta = self.asignar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertFalse(articulo.revisiones.exists())
        articulo.refresh_from_db()
        self.assertEqual(articulo.estado, Articulo.Estado.POSTULADO)
        self.assertEqual(respuesta.data["resumen"]["articulos_sin_asignar"], 1)
        self.assertIn("faltan 3", respuesta.data["sin_asignar"][0]["motivo"])

    def test_no_asigna_jurados_desactivados(self):
        inactivo = crear_usuario(
            "inactivo@ejemplo.com", Rol.Nombre.COMITE, especialidades=[self.si], activo=False
        )
        articulo = self.crear_articulo()

        self.asignar()

        self.assertNotIn(inactivo.id, self.jurados_de(articulo))

    # ------------------------- Asignaciones previas y repetir la ejecución
    def test_completa_un_articulo_que_ya_tenia_un_jurado(self):
        articulo = self.crear_articulo()
        Revision.objects.create(articulo=articulo, revisor=self.esp_ss[0])

        respuesta = self.asignar()

        jurados = self.jurados_de(articulo)
        self.assertEqual(len(jurados), 3)
        self.assertIn(self.esp_ss[0].id, jurados)
        nuevos = [j for j in respuesta.data["asignaciones"][0]["jurados"] if j["nuevo"]]
        self.assertEqual(len(nuevos), 2)

    def test_repetir_la_asignacion_no_duplica_nada(self):
        self.crear_articulo()
        self.asignar()

        respuesta = self.asignar()

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["resumen"]["articulos_asignados"], 0)
        self.assertEqual(Revision.objects.count(), 3)
        self.assertEqual(HistorialEstado.objects.count(), 1)

    # -------------------------------------- Artículos que no se asignan
    def test_articulo_sin_pdf_no_se_asigna_y_se_reporta(self):
        articulo = self.crear_articulo(con_pdf=False, titulo="Sin PDF")

        respuesta = self.asignar()

        self.assertFalse(articulo.revisiones.exists())
        self.assertEqual(respuesta.data["sin_pdf"], [{"id": articulo.id, "titulo": "Sin PDF"}])

    def test_articulo_deshabilitado_no_se_asigna(self):
        articulo = self.crear_articulo()
        articulo.deshabilitar(self.coordinador, "Fuera del alcance temático del evento.")

        self.asignar()

        self.assertFalse(articulo.revisiones.exists())

    def test_articulo_de_otra_edicion_no_se_asigna(self):
        hoy = timezone.localdate()
        anterior = Conferencia.objects.create(
            nombre="Nexo 2026", limite_postulacion=timezone.now() - timedelta(days=400),
            limite_revision=timezone.now() - timedelta(days=380),
            limite_correccion=timezone.now() - timedelta(days=370),
            limite_version_final=timezone.now() - timedelta(days=360),
            fecha_inicio_evento=hoy - timedelta(days=350), fecha_fin_evento=hoy - timedelta(days=348),
        )
        viejo = Articulo.objects.create(
            conferencia=anterior, linea_tematica=self.si, autor_responsable=self.autor,
            titulo="Viejo", resumen="R.", palabras_clave="IA",
        )

        self.asignar()

        self.assertFalse(viejo.revisiones.exists())

    # ----------------------------------------------------------- Plazos
    def test_con_la_postulacion_abierta_devuelve_400(self):
        self.conferencia.limite_postulacion = timezone.now() + timedelta(days=1)
        self.conferencia.save()
        self.crear_articulo()

        respuesta = self.asignar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("cuando cierre la postulación", respuesta.data["detail"])
        self.assertFalse(Revision.objects.exists())

    def test_con_el_plazo_de_revision_vencido_devuelve_400(self):
        self.conferencia.limite_revision = timezone.now() - timedelta(minutes=1)
        self.conferencia.save()

        respuesta = self.asignar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("plazo de revisión", respuesta.data["detail"])

    def test_sin_edicion_vigente_devuelve_400(self):
        self.conferencia.delete()

        respuesta = self.asignar()

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("No hay una edición vigente", respuesta.data["detail"])

    # ---------------------------------------------------------- Permisos
    def test_autor_y_admin_reciben_403(self):
        for usuario in (self.autor, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.asignar().status_code, status.HTTP_403_FORBIDDEN)

    def test_sin_token_devuelve_401(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.asignar().status_code, status.HTTP_401_UNAUTHORIZED)

    # ------------------------------------- Respuesta para el panel del Comité
    def test_respuesta_trae_la_carga_por_jurado(self):
        self.crear_articulo()

        respuesta = self.asignar()

        carga = {fila["id"]: fila["revisiones_pendientes"] for fila in respuesta.data["carga_por_jurado"]}
        self.assertEqual(sum(carga.values()), 3)
        self.assertEqual(carga[self.coordinador.id], 0)


class ReglasJuradosTests(APITestCase):
    """Reglas compartidas con la asignación manual (HU-26)."""

    def test_miembros_del_comite_solo_activos_y_con_rol(self):
        comite = crear_usuario("c@ejemplo.com", Rol.Nombre.COMITE, Rol.Nombre.AUTOR)
        crear_usuario("i@ejemplo.com", Rol.Nombre.COMITE, activo=False)
        crear_usuario("a@ejemplo.com", Rol.Nombre.AUTOR)

        self.assertEqual(list(miembros_del_comite()), [comite])

    def test_conflicto_por_autor_responsable_o_correo_de_coautor(self):
        autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR, Rol.Nombre.COMITE)
        coautor = crear_usuario("coautor@ejemplo.com", Rol.Nombre.COMITE)
        ajeno = crear_usuario("ajeno@ejemplo.com", Rol.Nombre.COMITE)
        articulo = Articulo.objects.create(
            conferencia=crear_conferencia(),
            linea_tematica=LineaTematica.objects.get(nombre="Sistemas Inteligentes"),
            autor_responsable=autor, titulo="T", resumen="R.", palabras_clave="IA",
        )
        AutorArticulo.objects.create(
            articulo=articulo, nombre_completo="Coautor", afiliacion="U",
            correo="COAUTOR@ejemplo.com", orden=1,
        )

        self.assertEqual(correos_en_conflicto(articulo), {"autor@ejemplo.com", "coautor@ejemplo.com"})
        self.assertTrue(tiene_conflicto(autor, articulo))
        self.assertTrue(tiene_conflicto(coautor, articulo))
        self.assertFalse(tiene_conflicto(ajeno, articulo))