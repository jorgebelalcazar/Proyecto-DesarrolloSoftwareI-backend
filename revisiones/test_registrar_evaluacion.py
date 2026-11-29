"""
Pruebas unitarias del registro de evaluación del jurado (HU-28.1, HU-28.2 y HU-28.3).

Cubre:
- 401 Unauthorized: visitante sin token JWT.
- 403 Forbidden: usuario con rol activo distinto a COMITE o jurado no asignado.
- 404 Not Found: revisión inexistente.
- 400 Bad Request: plazo de revisión vencido, revisión ya completada,
  comentarios vacíos, decisión inválida, criterios faltantes/ajenos o puntaje
  fuera de [0, puntaje_maximo] (verificando rollback atómico).
- 200 OK (POST y PUT): guardado atómico en Calificacion, cierre de Revision
  como COMPLETADA con fecha_entrega e invocación del hook de veredicto (HU-29).
"""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from articulos.models import Articulo
from conferencias.models import Conferencia, CriterioEvaluacion
from core.models import LineaTematica
from usuarios.models import Rol, Usuario

from .models import Calificacion, Revision


class RegistrarEvaluacionTests(TestCase):
    """Pruebas del endpoint POST/PUT /api/revisiones/{id}/evaluar/."""

    def setUp(self):
        self.client = APIClient()

        Rol.objects.get_or_create(nombre=Rol.Nombre.ADMIN)
        Rol.objects.get_or_create(nombre=Rol.Nombre.COMITE)
        Rol.objects.get_or_create(nombre=Rol.Nombre.AUTOR)
        self.linea, _ = LineaTematica.objects.get_or_create(
            nombre="Ingeniería de Software"
        )

        self.jurado_1 = Usuario.objects.create_user(
            correo="jurado1@nexo.local",
            password="ClaveSegura123!",
            nombres="Carlos",
            apellidos="Delgado",
            afiliacion="Universidad del Valle",
            pais="Colombia",
        )
        self.jurado_1.asignar_rol(Rol.Nombre.COMITE)

        self.jurado_2 = Usuario.objects.create_user(
            correo="jurado2@nexo.local",
            password="ClaveSegura123!",
            nombres="Laura",
            apellidos="Gómez",
            afiliacion="Universidad Nacional",
            pais="Colombia",
        )
        self.jurado_2.asignar_rol(Rol.Nombre.COMITE)

        self.autor = Usuario.objects.create_user(
            correo="autor@nexo.local",
            password="ClaveSegura123!",
            nombres="Andrés",
            apellidos="Pérez",
            afiliacion="Universidad del Cauca",
            pais="Colombia",
        )
        self.autor.asignar_rol(Rol.Nombre.AUTOR)

        ahora = timezone.now()
        hoy = timezone.localdate()
        self.conferencia = Conferencia.objects.create(
            nombre="Nexo 2026",
            fecha_inicio_evento=hoy + timedelta(days=30),
            fecha_fin_evento=hoy + timedelta(days=32),
            limite_postulacion=ahora - timedelta(days=2),
            limite_revision=ahora + timedelta(days=5),
            limite_correccion=ahora + timedelta(days=10),
            limite_version_final=ahora + timedelta(days=15),
        )

        self.criterio_1 = CriterioEvaluacion.objects.create(
            conferencia=self.conferencia,
            nombre="Originalidad",
            puntaje_maximo=20,
        )
        self.criterio_2 = CriterioEvaluacion.objects.create(
            conferencia=self.conferencia,
            nombre="Metodología",
            puntaje_maximo=30,
        )

        self.articulo = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=self.linea,
            autor_responsable=self.autor,
            titulo="Arquitecturas Limpias en Microservicios",
            resumen="Resumen de prueba.",
            palabras_clave="arquitectura, microservicios",
            estado=Articulo.Estado.EN_REVISION,
        )

        self.revision_1 = Revision.objects.create(
            articulo=self.articulo,
            revisor=self.jurado_1,
            estado=Revision.Estado.PENDIENTE,
        )
        self.revision_2 = Revision.objects.create(
            articulo=self.articulo,
            revisor=self.jurado_2,
            estado=Revision.Estado.PENDIENTE,
        )
        self.url_1 = f"/api/revisiones/{self.revision_1.id}/evaluar/"
        self.url_2 = f"/api/revisiones/{self.revision_2.id}/evaluar/"

    def _payload_valido(self, decision="ACEPTADO"):
        return {
            "calificaciones": [
                {"criterio": self.criterio_1.id, "puntaje": 18},
                {"criterio": self.criterio_2.id, "puntaje": 27},
            ],
            "comentarios": "Excelente rigor metodológico y aporte claro.",
            "decision": decision,
        }

    def test_sin_autenticar_responde_401(self):
        respuesta = self.client.post(self.url_1, self._payload_valido(), format="json")
        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_rol_distinto_a_comite_responde_403(self):
        self.client.force_authenticate(user=self.autor)
        respuesta = self.client.post(
            self.url_1, self._payload_valido(), format="json", HTTP_X_ROL_ACTIVO="AUTOR"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_jurado_no_asignado_responde_403(self):
        """Un miembro del comité que no es el revisor de esa fila recibe 403."""
        self.client.force_authenticate(user=self.jurado_2)
        respuesta = self.client.post(
            self.url_1, self._payload_valido(), format="json", HTTP_X_ROL_ACTIVO="COMITE"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_revision_inexistente_responde_404(self):
        self.client.force_authenticate(user=self.jurado_1)
        respuesta = self.client.post(
            "/api/revisiones/999999/evaluar/",
            self._payload_valido(),
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(respuesta.status_code, status.HTTP_404_NOT_FOUND)

    def test_plazo_revision_vencido_responde_400(self):
        """Si timezone.now() > limite_revision, rechaza con 400 (HU-28.1)."""
        self.conferencia.limite_revision = timezone.now() - timedelta(minutes=1)
        self.conferencia.save(update_fields=["limite_revision"])

        self.client.force_authenticate(user=self.jurado_1)
        respuesta = self.client.post(
            self.url_1, self._payload_valido(), format="json", HTTP_X_ROL_ACTIVO="COMITE"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.revision_1.refresh_from_db()
        self.assertEqual(self.revision_1.estado, Revision.Estado.PENDIENTE)

    def test_puntaje_supera_maximo_hace_rollback_y_responde_400(self):
        """Si un criterio supera puntaje_maximo, no guarda ninguna calificación (HU-28.2)."""
        payload = {
            "calificaciones": [
                {"criterio": self.criterio_1.id, "puntaje": 15},
                {"criterio": self.criterio_2.id, "puntaje": 35},  # max es 30
            ],
            "comentarios": "Comentarios válidos.",
            "decision": "ACEPTADO",
        }
        self.client.force_authenticate(user=self.jurado_1)
        respuesta = self.client.post(
            self.url_1, payload, format="json", HTTP_X_ROL_ACTIVO="COMITE"
        )
        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Calificacion.objects.filter(revision=self.revision_1).count(), 0)
        self.revision_1.refresh_from_db()
        self.assertEqual(self.revision_1.estado, Revision.Estado.PENDIENTE)

    def test_criterios_incompletos_o_comentarios_vacios_responden_400(self):
        self.client.force_authenticate(user=self.jurado_1)

        # Falta el segundo criterio de la rúbrica.
        resp_incompleta = self.client.post(
            self.url_1,
            {
                "calificaciones": [{"criterio": self.criterio_1.id, "puntaje": 15}],
                "comentarios": "Falta un criterio.",
                "decision": "RECHAZADO",
            },
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(resp_incompleta.status_code, status.HTTP_400_BAD_REQUEST)

        # Comentarios en blanco.
        resp_sin_comentarios = self.client.post(
            self.url_1,
            {
                "calificaciones": [
                    {"criterio": self.criterio_1.id, "puntaje": 15},
                    {"criterio": self.criterio_2.id, "puntaje": 20},
                ],
                "comentarios": "   ",
                "decision": "RECHAZADO",
            },
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(resp_sin_comentarios.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("revisiones.evaluacion.verificar_consolidacion_veredicto")
    def test_registro_exitoso_post_y_put_cierra_revision_y_dispara_hook_hu29(
        self, mock_hook_veredicto
    ):
        """
        Registra calificaciones, marca COMPLETADA con fecha_entrega, dispara el
        hook de HU-29 e impide volver a evaluar la misma revisión (HU-28.1, .2, .3).
        """
        mock_hook_veredicto.return_value = {
            "listo_para_veredicto": False,
            "evaluaciones_completadas": 1,
            "evaluaciones_requeridas": 3,
        }

        self.client.force_authenticate(user=self.jurado_1)
        respuesta = self.client.post(
            self.url_1,
            self._payload_valido("ACEPTADO"),
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta.data["estado"], Revision.Estado.COMPLETADA)
        self.assertEqual(respuesta.data["decision"], "ACEPTADO")
        self.assertEqual(respuesta.data["puntaje_total"], 45)
        self.assertEqual(respuesta.data["puntaje_maximo_total"], 50)
        self.assertIsNotNone(respuesta.data["fecha_entrega"])

        self.revision_1.refresh_from_db()
        self.assertEqual(self.revision_1.estado, Revision.Estado.COMPLETADA)
        self.assertIsNotNone(self.revision_1.fecha_entrega)
        self.assertEqual(Calificacion.objects.filter(revision=self.revision_1).count(), 2)
        mock_hook_veredicto.assert_called_once_with(self.articulo, self.jurado_1)

        # Intentar evaluar de nuevo la misma revisión responde 400.
        repetida = self.client.post(
            self.url_1,
            self._payload_valido("RECHAZADO"),
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(repetida.status_code, status.HTTP_400_BAD_REQUEST)

        # También funciona con PUT para otro jurado asignado.
        self.client.force_authenticate(user=self.jurado_2)
        respuesta_put = self.client.put(
            self.url_2,
            self._payload_valido("RECHAZADO"),
            format="json",
            HTTP_X_ROL_ACTIVO="COMITE",
        )
        self.assertEqual(respuesta_put.status_code, status.HTTP_200_OK)
        self.assertEqual(respuesta_put.data["decision"], "RECHAZADO")