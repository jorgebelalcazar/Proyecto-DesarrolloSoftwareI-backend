"""
Pruebas de las salas del evento (HU-35.1a).

Endpoints:
  - GET y POST /api/salas/
  - GET, PUT y PATCH /api/salas/{id}/

Cubren la parte de salas del caso de prueba CP-32 (HU-35.3a):
  - el Comité crea 3 salas -> 201;
  - un Autor no puede ver, crear ni editar salas -> 403.
Y además: nombre sin repetir en la edición (sin importar mayúsculas),
capacidad, enlace virtual solo http/https, edición asignada por el servidor,
salas de otra edición, edición con PATCH y PUT, sin DELETE, y reglas en la
base de datos.
"""

from datetime import timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from conferencias.models import Conferencia
from usuarios.models import Rol, Usuario

from .models import Sala


def crear_usuario(correo, *roles):
    """Crea un usuario de prueba con los roles indicados."""
    usuario = Usuario.objects.create_user(
        correo, "ClaveSegura123",
        nombres="Ana", apellidos="Prueba",
        afiliacion="Universidad del Valle", pais="Colombia",
    )
    for rol in roles:
        usuario.asignar_rol(rol)
    return usuario


def crear_conferencia(inicio_en_dias, nombre="Nexo 2027"):
    """Edición con el evento dentro de los días indicados (negativo: ya terminó)."""
    ahora = timezone.now()
    hoy = timezone.localdate()
    return Conferencia.objects.create(
        nombre=nombre,
        limite_postulacion=ahora + timedelta(days=inicio_en_dias - 40),
        limite_revision=ahora + timedelta(days=inicio_en_dias - 30),
        limite_correccion=ahora + timedelta(days=inicio_en_dias - 20),
        limite_version_final=ahora + timedelta(days=inicio_en_dias - 10),
        fecha_inicio_evento=hoy + timedelta(days=inicio_en_dias),
        fecha_fin_evento=hoy + timedelta(days=inicio_en_dias + 4),
    )


def sala(nombre="Sala 1", capacidad=40, **cambios):
    """Datos de una sala válida; "cambios" reemplaza o agrega campos."""
    return {"nombre": nombre, "capacidad": capacidad, **cambios}


class SalasTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        """Datos comunes, creados UNA vez para todas las pruebas de la clase."""
        cls.admin = crear_usuario("admin@ejemplo.com", Rol.Nombre.ADMIN)
        cls.comite = crear_usuario("comite@ejemplo.com", Rol.Nombre.COMITE)
        cls.autor = crear_usuario("autor@ejemplo.com", Rol.Nombre.AUTOR)
        cls.vigente = crear_conferencia(90)
        cls.pasada = crear_conferencia(-30, nombre="Nexo 2026")

    def setUp(self):
        self.url = reverse("agenda:salas")
        self.client.force_authenticate(user=self.comite)

    def crear(self, datos, usuario=None):
        """Atajo: POST /api/salas/ como "usuario" (por defecto, el Comité)."""
        self.client.force_authenticate(user=usuario or self.comite)
        return self.client.post(self.url, datos, format="json")

    def detalle(self, sala_id):
        """Dirección de una sala: /api/salas/{id}/."""
        return reverse("agenda:sala-detalle", args=[sala_id])

    # --------------------------------------------- CP-32: crear 3 salas
    def test_el_comite_crea_tres_salas_en_la_edicion_vigente(self):
        for nombre, capacidad in (("Sala 1", 40), ("Auditorio", 200), ("Sala virtual", 500)):
            respuesta = self.crear(sala(nombre, capacidad))
            self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
            self.assertEqual(respuesta.data["conferencia"], self.vigente.id)

        lista = self.client.get(self.url)

        self.assertEqual(lista.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [s["nombre"] for s in lista.data], ["Auditorio", "Sala 1", "Sala virtual"]
        )

    def test_el_admin_tambien_crea_salas(self):
        respuesta = self.crear(sala(), usuario=self.admin)
        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    def test_la_respuesta_trae_todos_los_datos_de_la_sala(self):
        enlace = "https://meet.google.com/abc-defg-hij"

        respuesta = self.crear(sala("  Sala 2  ", 30, enlace_virtual=enlace))

        self.assertEqual(set(respuesta.data), {"id", "conferencia", "nombre", "capacidad", "enlace_virtual"})
        self.assertEqual(respuesta.data["nombre"], "Sala 2")  # sin espacios sobrantes
        self.assertEqual(respuesta.data["enlace_virtual"], enlace)

    def test_el_enlace_virtual_es_opcional(self):
        respuesta = self.crear(sala())

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(respuesta.data["enlace_virtual"], "")

    def test_la_edicion_la_asigna_el_servidor(self):
        respuesta = self.crear(sala(conferencia=self.pasada.id))

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Sala.objects.get().conferencia, self.vigente)

    # ------------------------------------------- CP-32: bloqueo por rol
    def test_un_autor_recibe_403_al_ver_crear_o_editar(self):
        existente = Sala.objects.create(conferencia=self.vigente, nombre="Sala 1", capacidad=40)
        self.client.force_authenticate(user=self.autor)

        respuestas = [
            self.client.get(self.url),
            self.client.post(self.url, sala("Sala 2"), format="json"),
            self.client.get(self.detalle(existente.id)),
            self.client.patch(self.detalle(existente.id), {"capacidad": 1}, format="json"),
        ]

        for respuesta in respuestas:
            self.assertEqual(respuesta.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Sala.objects.count(), 1)
        existente.refresh_from_db()
        self.assertEqual(existente.capacidad, 40)

    def test_sin_token_devuelve_401(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)
    # ------------------------------------------------------- Validaciones
    def test_un_nombre_repetido_en_la_edicion_devuelve_400(self):
        self.crear(sala("Sala 1"))

        respuesta = self.crear(sala("SALA 1"))

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(respuesta.data["nombre"], ["Ya existe una sala con este nombre en esta edición."])
        self.assertEqual(Sala.objects.count(), 1)

    def test_el_mismo_nombre_si_puede_estar_en_otra_edicion(self):
        Sala.objects.create(conferencia=self.pasada, nombre="Sala 1", capacidad=40)

        respuesta = self.crear(sala("Sala 1"))

        self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    def test_datos_invalidos_devuelven_400_en_el_campo(self):
        casos = [
            ("nombre", sala(nombre="   ")),
            ("nombre", sala(nombre="A" * 101)),
            ("capacidad", sala(capacidad=0)),
            ("capacidad", sala(capacidad=-5)),
            ("capacidad", sala(capacidad=10001)),
            ("capacidad", sala(capacidad="muchos")),
            ("enlace_virtual", sala(enlace_virtual="no-es-un-enlace")),
            ("enlace_virtual", sala(enlace_virtual="javascript:alert(1)")),
            ("enlace_virtual", sala(enlace_virtual="ftp://archivos.univalle.edu.co")),
        ]
        for campo, datos in casos:
            with self.subTest(campo=campo, datos=datos):
                respuesta = self.crear(datos)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(campo, respuesta.data)
        self.assertFalse(Sala.objects.exists())

    def test_capacidad_de_1_y_de_10000_si_se_aceptan(self):
        for numero, capacidad in enumerate((1, 10000)):
            with self.subTest(capacidad=capacidad):
                respuesta = self.crear(sala(f"Sala {numero}", capacidad))
                self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)

    def test_si_dos_peticiones_crean_el_mismo_nombre_la_segunda_recibe_400(self):
        """
        Simula la carrera: la validación no ve la sala repetida, pero la base
        de datos sí (uk_sala_nombre). La respuesta es 400, no 500.
        """
        Sala.objects.create(conferencia=self.vigente, nombre="Sala 1", capacidad=40)

        with patch.object(Sala.objects, "filter") as filtro:
            filtro.return_value.exists.return_value = False
            respuesta = self.crear(sala("sala 1"))

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("nombre", respuesta.data)
        self.assertEqual(Sala.objects.count(), 1)

    # ----------------------------------------------- Edición sin vigente
    def test_sin_edicion_vigente_no_se_crean_salas_y_la_lista_es_vacia(self):
        Conferencia.objects.filter(pk=self.vigente.pk).delete()

        creada = self.crear(sala())
        lista = self.client.get(self.url)

        self.assertEqual(creada.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("No hay una edición", str(creada.data["detail"]))
        self.assertEqual(lista.data, [])

    # ------------------------------------------------- Salas de otra edición
    def test_la_lista_trae_solo_las_salas_de_la_edicion_pedida(self):
        Sala.objects.create(conferencia=self.vigente, nombre="Sala nueva", capacidad=40)
        Sala.objects.create(conferencia=self.pasada, nombre="Sala vieja", capacidad=40)

        vigente = self.client.get(self.url)
        pasada = self.client.get(self.url, {"conferencia": self.pasada.id})
        invalida = self.client.get(self.url, {"conferencia": "abc"})

        self.assertEqual([s["nombre"] for s in vigente.data], ["Sala nueva"])
        self.assertEqual([s["nombre"] for s in pasada.data], ["Sala vieja"])
        self.assertEqual(invalida.status_code, status.HTTP_400_BAD_REQUEST)

    # ----------------------------------------------------- Editar (PUT/PATCH)
    def test_editar_una_sala_con_patch_y_con_put(self):
        existente = Sala.objects.create(conferencia=self.vigente, nombre="Sala 1", capacidad=40)

        parcial = self.client.patch(self.detalle(existente.id), {"capacidad": 60}, format="json")
        completa = self.client.put(
            self.detalle(existente.id),
            sala("Sala Principal", 80, enlace_virtual="https://zoom.us/j/123"),
            format="json",
        )

        self.assertEqual(parcial.status_code, status.HTTP_200_OK)
        self.assertEqual(completa.status_code, status.HTTP_200_OK)
        existente.refresh_from_db()
        self.assertEqual(
            (existente.nombre, existente.capacidad, existente.enlace_virtual),
            ("Sala Principal", 80, "https://zoom.us/j/123"),
        )

    def test_al_editar_se_puede_cambiar_solo_las_mayusculas_del_nombre(self):
        existente = Sala.objects.create(conferencia=self.vigente, nombre="sala 1", capacidad=40)

        respuesta = self.client.patch(self.detalle(existente.id), {"nombre": "Sala 1"}, format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)

    def test_al_editar_no_se_puede_usar_el_nombre_de_otra_sala(self):
        Sala.objects.create(conferencia=self.vigente, nombre="Auditorio", capacidad=200)
        existente = Sala.objects.create(conferencia=self.vigente, nombre="Sala 1", capacidad=40)

        respuesta = self.client.patch(self.detalle(existente.id), {"nombre": "auditorio"}, format="json")

        self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("nombre", respuesta.data)

    def test_al_editar_la_sala_sigue_en_su_edicion(self):
        existente = Sala.objects.create(conferencia=self.pasada, nombre="Sala 1", capacidad=40)

        respuesta = self.client.patch(
            self.detalle(existente.id), {"conferencia": self.vigente.id}, format="json"
        )

        self.assertEqual(respuesta.status_code, status.HTTP_200_OK)
        existente.refresh_from_db()
        self.assertEqual(existente.conferencia, self.pasada)

    def test_no_se_puede_borrar_una_sala_y_una_inexistente_da_404(self):
        existente = Sala.objects.create(conferencia=self.vigente, nombre="Sala 1", capacidad=40)

        borrar = self.client.delete(self.detalle(existente.id))
        inexistente = self.client.get(self.detalle(99999))

        self.assertEqual(borrar.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(inexistente.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(Sala.objects.filter(pk=existente.pk).exists())

    # ----------------------------------------------- Reglas en la base de datos
    def test_la_base_de_datos_rechaza_nombres_repetidos_y_capacidad_cero(self):
        """Aunque se guarde sin pasar por la API, PostgreSQL rechaza la sala."""
        Sala.objects.create(conferencia=self.vigente, nombre="Sala 1", capacidad=40)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Sala.objects.create(conferencia=self.vigente, nombre="SALA 1", capacidad=40)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sala.objects.create(conferencia=self.vigente, nombre="Sala 2", capacidad=0)