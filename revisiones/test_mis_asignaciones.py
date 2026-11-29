"""
Pruebas unitarias de la bandeja de revisiones del jurado (HU-27.1 y HU-27.2).

Cubre:
- 200 OK: listado paginado con metadatos del artículo y URL firmada de la última versión PDF.
- Aislamiento por revisor: cada jurado solo ve las revisiones donde revisor_id == request.user.id.
- 401 Unauthorized: rechazo cuando no hay sesión autenticada.
- 403 Forbidden: rechazo cuando el rol activo no es COMITE (por ejemplo AUTOR).
- Rendimiento: tiempo de respuesta <= 1.5 segundos.
"""

import time
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from articulos.models import Articulo, VersionArticulo
from conferencias.models import Conferencia
from core.models import LineaTematica
from usuarios.models import Rol, Usuario

from .models import Revision


class MisAsignacionesRevisionTests(TestCase):
    """Pruebas del endpoint GET /api/revisiones/mis-asignaciones/."""

    URL = "/api/revisiones/mis-asignaciones/"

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
            limite_postulacion=ahora + timedelta(days=5),
            limite_revision=ahora + timedelta(days=15),
            limite_correccion=ahora + timedelta(days=20),
            limite_version_final=ahora + timedelta(days=25),
        )

        self.articulo_1 = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=self.linea,
            autor_responsable=self.autor,
            titulo="Arquitecturas Limpias en Microservicios",
            resumen="Resumen de prueba sobre arquitecturas limpias.",
            palabras_clave="arquitectura, microservicios",
            estado=Articulo.Estado.EN_REVISION,
        )
        VersionArticulo.objects.create(
            articulo=self.articulo_1,
            tipo=VersionArticulo.Tipo.INICIAL,
            numero=1,
            ruta_pdf="articulos/1/v1.pdf",
        )
        VersionArticulo.objects.create(
            articulo=self.articulo_1,
            tipo=VersionArticulo.Tipo.CORRECCION,
            numero=2,
            ruta_pdf="articulos/1/v2.pdf",
        )

        self.articulo_2 = Articulo.objects.create(
            conferencia=self.conferencia,
            linea_tematica=self.linea,
            autor_responsable=self.autor,
            titulo="Optimización de Consultas en PostgreSQL",
            resumen="Resumen de prueba sobre índices y planes de ejecución.",
            palabras_clave="postgresql, bases de datos",
            estado=Articulo.Estado.EN_REVISION,
        )

        self.revision_j1 = Revision.objects.create(
            articulo=self.articulo_1,
            revisor=self.jurado_1,
            estado=Revision.Estado.PENDIENTE,
        )
        self.revision_j2 = Revision.objects.create(
            articulo=self.articulo_2,
            revisor=self.jurado_2,
            estado=Revision.Estado.PENDIENTE,
        )

    def test_sin_autenticar_responde_401(self):
        """Un visitante sin token JWT recibe 401 Unauthorized."""
        respuesta = self.client.get(self.URL)
        self.assertEqual(respuesta.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_rol_distinto_a_comite_responde_403(self):
        """Un usuario con rol activo AUTOR recibe 403 Forbidden."""
        self.client.force_authenticate(user=self.autor)
        respuesta = self.client.get(self.URL, HTTP_X_ROL_ACTIVO="AUTOR")
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    def test_usuario_comite_con_encabezado_autor_responde_403(self):
        """Si un miembro del comité actúa con rol activo AUTOR, recibe 403 Forbidden."""
        self.jurado_1.asignar_rol(Rol.Nombre.AUTOR)
        self.client.force_authenticate(user=self.jurado_1)
        respuesta = self.client.get(self.URL, HTTP_X_ROL_ACTIVO="AUTOR")
        self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)

    @patch(
        "revisiones.serializers.crear_url_firmada_pdf",
        return_value="https://supabase.local/storage/v1/object/sign/articulos/v2.pdf?token=abc",
    )
    def test_bandeja_filtra_por_revisor_y_entrega_metadatos_y_url_pdf(self, mock_url_firmada):
        """
        El jurado recibe únicamente sus propias asignaciones con título, línea
        temática, estado, fecha límite y URL firmada de la última versión PDF.
        """
        self.client.force_authenticate(user=self.jurado_1)

        inicio = time.perf_counter()
        respuesta = self.client.get(self.URL, HTTP_X_ROL_ACTIVO="COMITE")
        duracion = time.perf_counter() - inicio

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        self.assertLessEqual(duracion, 1.5)

        self.assertEqual(respuesta.data["count"], 1)
        resultados = respuesta.data["results"]
        self.assertEqual(len(resultados), 1)

        item = resultados[0]
        self.assertEqual(item["id"], self.revision_j1.id)
        self.assertEqual(item["articulo_id"], self.articulo_1.id)
        self.assertEqual(item["titulo"], "Arquitecturas Limpias en Microservicios")
        self.assertEqual(item["linea_tematica"]["nombre"], "Ingeniería de Software")
        self.assertEqual(item["estado_revision"], Revision.Estado.PENDIENTE)
        self.assertIn("fecha_limite", item)
        self.assertTrue(item["puede_evaluar"])

        self.assertEqual(item["version_pdf"], 2)
        self.assertEqual(
            item["url_pdf"],
            "https://supabase.local/storage/v1/object/sign/articulos/v2.pdf?token=abc",
        )
        mock_url_firmada.assert_called_once_with("articulos/1/v2.pdf")