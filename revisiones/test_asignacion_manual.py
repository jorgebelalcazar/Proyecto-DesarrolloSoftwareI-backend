"""
Pruebas de la asignación manual de los 3 jurados de un artículo (HU-26).

Endpoint: GET y PUT /api/articulos/{id}/evaluadores/

Cubren los casos de prueba de QA:
  - CP-22a (HU-26.3a): la reasignación manual funciona, y se rechazan (400)
    los jurados repetidos o una terna distinta de 3.
  - CP-22b (HU-26.3b): un usuario con rol activo Autor recibe 403.
Y además: rol Comité y cuenta activa, conflicto de interés, protección de
los jurados que ya evaluaron, conservar a los jurados que siguen, constancia
en el historial, ventana de revisión, estados que ya no admiten cambios y
los datos del selector del Comité (GET).
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from articulos.models import Articulo, AutorArticulo, HistorialEstado
from core.models import LineaTematica
from usuarios.models import Rol

from .models import Revision
from .test_asignacion_automatica import crear_conferencia, crear_usuario


class AsignacionManualTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.si = LineaTematica.objects.get(nombre="Sistemas Inteligentes")
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        cls.gestor = crear_usuario("gestor@ejemplo.com", Rol.Nombre.COMITE)
        cls.j1, cls.j2, cls.j3, cls.j4 = (
            crear_usuario(f"j{n}@ejemplo.com", Rol.Nombre.COMITE, especialidades=[cls.si])
            for n in range(1, 5)
        )

    def setUp(self):
        self.conferencia = crear_conferencia()  # postulación cerrada, revisión abierta
        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia, linea_tematica=self.si,
            autor_responsable=self.autor, titulo="Arquitectura limpia",
            resumen="Resumen.", palabras_clave="django",
        )
        self.url = reverse("articulos:evaluadores", args=[self.articulo.id])
        self.client.force_authenticate(user=self.gestor)

    # ------------------------------------------------------------- Ayudas
    def asignar(self, *usuarios, ids=None):
        datos = {"evaluadores": ids if ids is not None else [u.id for u in usuarios]}
        return self.client.put(self.url, datos, format="json")

    def jurados(self):
        return set(self.articulo.revisiones.values_list("revisor_id", flat=True))

    def completar(self, jurado):
        Revision.objects.filter(articulo=self.articulo, revisor=jurado).update(
            estado=Revision.Estado.COMPLETADA, decision=Revision.Decision.ACEPTADO,
            comentarios="Bien.", fecha_entrega=timezone.now(),
        )

    # --------------------------------------------- CP-22a: asignación exitosa
    def test_cp22a_comite_asigna_3_jurados(self):
        respuesta = self.asignar(self.j1, self.j2, self.j3)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(self.jurados(), {self.j1.id, self.j2.id, self.j3.id})
        self.assertEqual([j["id"] for j in respuesta.data["jurados"]], [self.j1.id, self.j2.id, self.j3.id])
        for revision in self.articulo.revisiones.all():
            self.assertEqual(revision.estado, Revision.Estado.PENDIENTE)
            self.assertEqual(revision.asignado_por, self.gestor)

    def test_articulo_postulado_pasa_a_en_revision_con_historial(self):
        self.asignar(self.j1, self.j2, self.j3)

        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.EN_REVISION)
        fila = HistorialEstado.objects.get(articulo=self.articulo)
        self.assertEqual((fila.estado_anterior, fila.estado_nuevo), ("POSTULADO", "EN_REVISION"))
        self.assertIn("HU-26", fila.observacion)

    # ----------------------------------------------------- Reasignación
    def test_reasignar_conserva_a_los_jurados_que_siguen(self):
        self.asignar(self.j1, self.j2, self.j3)
        original = Revision.objects.get(articulo=self.articulo, revisor=self.j1)

        respuesta = self.asignar(self.j1, self.j2, self.j4)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(self.jurados(), {self.j1.id, self.j2.id, self.j4.id})
        sigue = Revision.objects.get(articulo=self.articulo, revisor=self.j1)
        self.assertEqual((sigue.id, sigue.fecha_asignacion), (original.id, original.fecha_asignacion))
        self.assertEqual([u["id"] for u in respuesta.data["entran"]], [self.j4.id])
        self.assertEqual([u["id"] for u in respuesta.data["salen"]], [self.j3.id])

    def test_reasignar_deja_constancia_en_el_historial(self):
        self.asignar(self.j1, self.j2, self.j3)

        self.asignar(self.j1, self.j2, self.j4)

        fila = HistorialEstado.objects.filter(articulo=self.articulo).latest("id")
        self.assertEqual((fila.estado_anterior, fila.estado_nuevo), ("EN_REVISION", "EN_REVISION"))
        self.assertIn("Salen: j3@ejemplo.com", fila.observacion)
        self.assertIn("Entran: j4@ejemplo.com", fila.observacion)

    def test_enviar_la_misma_terna_no_cambia_nada(self):
        self.asignar(self.j1, self.j2, self.j3)

        respuesta = self.asignar(self.j3, self.j1, self.j2)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["entran"], [])
        self.assertEqual(HistorialEstado.objects.filter(articulo=self.articulo).count(), 1)

    def test_completa_lo_que_dejo_la_asignacion_automatica(self):
        Revision.objects.create(articulo=self.articulo, revisor=self.j1)

        respuesta = self.asignar(self.j1, self.j2, self.j3)

        self.assertEqual(len(respuesta.data["entran"]), 2)
        self.assertEqual(self.articulo.revisiones.count(), 3)

    # ------------------------- Jurados que ya evaluaron (criterio 3)
    def test_no_se_retira_a_un_jurado_que_ya_evaluo(self):
        self.asignar(self.j1, self.j2, self.j3)
        self.completar(self.j1)

        respuesta = self.asignar(self.j2, self.j3, self.j4)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("ya registró su evaluación", respuesta.data["detail"])
        self.assertEqual(self.jurados(), {self.j1.id, self.j2.id, self.j3.id})

    def test_se_cambian_pendientes_conservando_al_que_ya_evaluo(self):
        self.asignar(self.j1, self.j2, self.j3)
        self.completar(self.j1)

        respuesta = self.asignar(self.j1, self.j2, self.j4)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(
            Revision.objects.get(articulo=self.articulo, revisor=self.j1).estado,
            Revision.Estado.COMPLETADA,
        )

    def test_se_conserva_un_jurado_ya_asignado_aunque_hoy_este_desactivado(self):
        self.asignar(self.j1, self.j2, self.j3)
        self.completar(self.j1)
        self.j1.activo = False
        self.j1.save()

        respuesta = self.asignar(self.j1, self.j2, self.j4)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)

    # ------------------------------------- CP-22a: forma de la terna
    def test_cp22a_rechaza_terna_incompleta_repetida_o_mal_formada(self):
        casos = {
            "dos jurados": [self.j1.id, self.j2.id],
            "cuatro jurados": [self.j1.id, self.j2.id, self.j3.id, self.j4.id],
            "jurado repetido": [self.j1.id, self.j1.id, self.j2.id],
            "no es una lista": "1,2,3",
        }
        for caso, ids in casos.items():
            with self.subTest(caso=caso):
                respuesta = self.asignar(ids=ids)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("evaluadores", respuesta.data)
        self.assertFalse(self.articulo.revisiones.exists())

    def test_rechaza_usuarios_que_no_pueden_ser_jurados(self):
        inactivo = crear_usuario("inactivo@ejemplo.com", Rol.Nombre.COMITE, activo=False)
        casos = {
            "sin rol Comité": self.autor.id,
            "desactivado": inactivo.id,
            "inexistente": 99999,
        }
        for caso, invalido in casos.items():
            with self.subTest(caso=caso):
                respuesta = self.asignar(ids=[self.j1.id, self.j2.id, invalido])

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(str(invalido), respuesta.data["detail"])
        self.assertFalse(self.articulo.revisiones.exists())

    # ------------------------------------------- Conflicto de interés
    def test_rechaza_al_coautor_y_al_autor_responsable(self):
        AutorArticulo.objects.create(
            articulo=self.articulo, nombre_completo="J4", afiliacion="Univalle",
            correo="J4@Ejemplo.com", orden=1,
        )
        autor_comite = crear_usuario("autor.comite@ejemplo.com", Rol.Nombre.COMITE)
        self.articulo.autor_responsable = autor_comite
        self.articulo.save()

        for usuario in (self.j4, autor_comite):
            with self.subTest(usuario=usuario.correo):
                respuesta = self.asignar(self.j1, self.j2, usuario)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("Conflicto de interés", respuesta.data["detail"])
        self.assertFalse(self.articulo.revisiones.exists())

    # --------------------------------- Estados y ventana de revisión
    def test_no_admite_cambios_con_veredicto(self):
        for estado in (Articulo.Estado.APROBADO, Articulo.Estado.RECHAZADO):
            with self.subTest(estado=estado):
                Articulo.objects.filter(pk=self.articulo.pk).update(estado=estado)

                respuesta = self.asignar(self.j1, self.j2, self.j3)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("ya no admite cambios", respuesta.data["detail"])
        self.assertFalse(self.articulo.revisiones.exists())

    def test_no_admite_cambios_si_esta_deshabilitado(self):
        self.articulo.deshabilitar(self.gestor, "Fuera del alcance temático del evento.")

        respuesta = self.asignar(self.j1, self.j2, self.j3)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("DESHABILITADO", respuesta.data["detail"])

    def test_con_la_postulacion_abierta_devuelve_400(self):
        self.conferencia.limite_postulacion = timezone.now() + timedelta(days=1)
        self.conferencia.save()

        respuesta = self.asignar(self.j1, self.j2, self.j3)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("cuando cierre la postulación", respuesta.data["detail"])

    def test_con_el_plazo_de_revision_vencido_devuelve_400(self):
        self.conferencia.limite_revision = timezone.now() - timedelta(minutes=1)
        self.conferencia.save()

        respuesta = self.asignar(self.j1, self.j2, self.j3)

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)

    # ------------------------------------------- CP-22b: permisos
    def test_cp22b_autor_y_admin_reciben_403(self):
        for usuario in (self.autor, self.admin):
            with self.subTest(usuario=usuario.correo):
                self.client.force_authenticate(user=usuario)
                self.assertEqual(self.asignar(self.j1, self.j2, self.j3).status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.client.get(self.url).status_code, status.HTTP_403_FORBIDDEN)

    def test_sin_token_devuelve_401(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.asignar(self.j1, self.j2, self.j3).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_articulo_inexistente_devuelve_404(self):
        url = reverse("articulos:evaluadores", args=[99999])
        respuesta = self.client.put(url, {"evaluadores": [self.j1.id, self.j2.id, self.j3.id]}, format="json")
        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------- GET: datos del selector (HU-26.2a)
    def test_get_lista_jurados_actuales_y_candidatos_sin_conflicto(self):
        self.asignar(self.j1, self.j2, self.j3)
        AutorArticulo.objects.create(
            articulo=self.articulo, nombre_completo="J4", afiliacion="U",
            correo="j4@ejemplo.com", orden=1,
        )

        respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        actuales = {j["id"]: j["estado_revision"] for j in respuesta.data["jurados_actuales"]}
        self.assertEqual(actuales, {self.j1.id: "PENDIENTE", self.j2.id: "PENDIENTE", self.j3.id: "PENDIENTE"})
        candidatos = {c["id"]: c for c in respuesta.data["candidatos"]}
        self.assertNotIn(self.j4.id, candidatos)  # coautor: conflicto de interés
        self.assertTrue(candidatos[self.j1.id]["especialista"])
        self.assertEqual(candidatos[self.j1.id]["revisiones_pendientes"], 1)
        self.assertEqual(candidatos[self.j1.id]["especialidades"], ["Sistemas Inteligentes"])
        self.assertFalse(candidatos[self.gestor.id]["especialista"])