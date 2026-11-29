from datetime import date, timedelta
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from conferencias.models import Conferencia
from core.models import LineaTematica
from revisiones.models import Revision
from usuarios.models import Rol
from .models import Articulo, AutorArticulo, HistorialEstado

Usuario = get_user_model()


class AsignarEvaluadoresTests(APITestCase):
    def setUp(self):
        self.rol_comite, _ = Rol.objects.get_or_create(nombre="COMITE")
        self.rol_autor, _ = Rol.objects.get_or_create(nombre="AUTOR")
        self.rol_admin, _ = Rol.objects.get_or_create(nombre="ADMIN")

        self.linea, _ = LineaTematica.objects.get_or_create(
            nombre="Sistemas de Software"
        )

        ahora = timezone.now()
        hoy = date.today()
        self.conferencia = Conferencia.objects.create(
            nombre="Nexo Test 2027",
            fecha_inicio_evento=hoy + timedelta(days=60),
            fecha_fin_evento=hoy + timedelta(days=62),
            limite_postulacion=ahora + timedelta(days=10),
            limite_revision=ahora + timedelta(days=20),
            limite_correccion=ahora + timedelta(days=30),
            limite_version_final=ahora + timedelta(days=40),
        )

        self.comite_gestor = self._crear_usuario("gestor@nexo.edu.co", [self.rol_comite])
        self.autor = self._crear_usuario("autor@nexo.edu.co", [self.rol_autor])
        self.admin = self._crear_usuario("admin@nexo.edu.co", [self.rol_admin])

        self.eval1 = self._crear_usuario("eval1@nexo.edu.co", [self.rol_comite])
        self.eval2 = self._crear_usuario("eval2@nexo.edu.co", [self.rol_comite])
        self.eval3 = self._crear_usuario("eval3@nexo.edu.co", [self.rol_comite])
        self.eval4 = self._crear_usuario("eval4@nexo.edu.co", [self.rol_comite])

        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=self.linea,
            autor_responsable=self.autor,
            titulo="Arquitectura limpia en sistemas académicos",
            resumen="Resumen de prueba para asignación de evaluadores.",
            palabras_clave="django, arquitectura",
        )
        self.url = f"/api/articulos/{self.articulo.id}/evaluadores/"

    def _crear_usuario(self, correo, roles):
        user = Usuario.objects.create_user(
            correo=correo,
            password="Password123*",
            nombres="Nombre",
            apellidos="Apellido",
            activo=True,
        )
        user.roles.set(roles)
        return user

    def test_comite_asigna_3_evaluadores_exitosamente(self):
        self.client.force_authenticate(user=self.comite_gestor)
        res = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        revisiones = Revision.objects.filter(articulo=self.articulo)
        self.assertEqual(revisiones.count(), 3)
        self.assertTrue(all(r.asignado_por_id == self.comite_gestor.id for r in revisiones))
        self.assertTrue(all(r.estado == Revision.Estado.PENDIENTE for r in revisiones))

        self.articulo.refresh_from_db()
        self.assertEqual(self.articulo.estado, Articulo.Estado.EN_REVISION)
        self.assertTrue(
            HistorialEstado.objects.filter(
                articulo=self.articulo, estado_nuevo=Articulo.Estado.EN_REVISION
            ).exists()
        )

    def test_put_reemplaza_terna_pendiente_sin_duplicar(self):
        self.client.force_authenticate(user=self.comite_gestor)
        self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        res = self.client.put(
            self.url,
            {"evaluadores": [self.eval2.id, self.eval3.id, self.eval4.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        ids_guardados = list(
            Revision.objects.filter(articulo=self.articulo).values_list(
                "revisor_id", flat=True
            )
        )
        self.assertEqual(ids_guardados, [self.eval2.id, self.eval3.id, self.eval4.id])

    def test_autor_o_admin_reciben_403(self):
        self.client.force_authenticate(user=self.autor)
        res_autor = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="AUTOR",
        )
        self.assertEqual(res_autor.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        res_admin = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="ADMIN",
        )
        self.assertEqual(res_admin.status_code, status.HTTP_403_FORBIDDEN)

    def test_rechaza_cantidad_distinta_de_3_o_duplicados(self):
        self.client.force_authenticate(user=self.comite_gestor)

        res_dos = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res_dos.status_code, status.HTTP_400_BAD_REQUEST)

        res_dup = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval1.id, self.eval2.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rechaza_usuario_sin_rol_comite(self):
        self.client.force_authenticate(user=self.comite_gestor)
        res = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.admin.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rechaza_conflicto_interes_con_autor_o_coautor(self):
        self.autor.roles.add(self.rol_comite)

        coautor_comite = self._crear_usuario("coautor@nexo.edu.co", [self.rol_comite])
        AutorArticulo.objects.create(
            articulo=self.articulo,
            nombre_completo="Coautor Comité",
            afiliacion="Univalle",
            correo="coautor@nexo.edu.co",
            orden=1,
        )

        self.client.force_authenticate(user=self.comite_gestor)
        res_autor = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.autor.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res_autor.status_code, status.HTTP_400_BAD_REQUEST)

        res_coautor = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, coautor_comite.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res_coautor.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rechaza_articulo_deshabilitado(self):
        self.articulo.deshabilitar(
            usuario=self.comite_gestor, motivo="Fuera de alcance del evento."
        )
        self.client.force_authenticate(user=self.comite_gestor)
        res = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rechaza_reemplazar_jurado_con_revision_completada(self):
        self.client.force_authenticate(user=self.comite_gestor)
        self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )

        # Cumplimos el CheckConstraint ck_revision_estado_coherente al completar
        Revision.objects.filter(
            articulo=self.articulo, revisor=self.eval1
        ).update(
            estado=Revision.Estado.COMPLETADA,
            decision=Revision.Decision.ACEPTADO,
            comentarios="Buen trabajo metodológico.",
            fecha_entrega=timezone.now(),
        )

        # Intentar cambiar a eval1 por eval4 debe fallar con 400
        res = self.client.put(
            self.url,
            {"evaluadores": [self.eval4.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(
            Revision.objects.filter(
                articulo=self.articulo,
                revisor=self.eval1,
                estado=Revision.Estado.COMPLETADA,
            ).exists()
        )

    def test_permite_reemplazar_jurado_pendiente_conservando_completado(self):
        self.client.force_authenticate(user=self.comite_gestor)
        self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval3.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )

        Revision.objects.filter(
            articulo=self.articulo, revisor=self.eval1
        ).update(
            estado=Revision.Estado.COMPLETADA,
            decision=Revision.Decision.ACEPTADO,
            comentarios="Cumple con los criterios.",
            fecha_entrega=timezone.now(),
        )

        # Reemplazar a eval3 (pendiente) por eval4 manteniendo a eval1 (completada)
        res = self.client.put(
            self.url,
            {"evaluadores": [self.eval1.id, self.eval2.id, self.eval4.id]},
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(Revision.objects.filter(articulo=self.articulo).count(), 3)
        self.assertTrue(
            Revision.objects.filter(
                articulo=self.articulo,
                revisor=self.eval1,
                estado=Revision.Estado.COMPLETADA,
            ).exists()
        )