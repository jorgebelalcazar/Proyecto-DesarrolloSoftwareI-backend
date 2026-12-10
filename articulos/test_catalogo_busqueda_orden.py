"""
Pruebas de la búsqueda por autor y del orden del catálogo (HU-18).

Endpoint: GET /api/articulos/   (rol activo COMITE o ADMIN)

Cubren:
  - ?search= también encuentra por el nombre o el apellido del autor
    responsable y por el nombre de un coautor, sin repetir artículos.
  - ?ordering= por título, fecha o estado, ascendente o descendente,
    con desempate por id (paginación estable).
  - Un campo de orden no permitido responde 400 con las opciones.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from core.models import LineaTematica
from usuarios.models import Rol, Usuario

from .models import Articulo, AutorArticulo
from .test_detalle_articulo import crear_conferencia


def crear_autor(correo, nombres, apellidos):
    usuario = Usuario.objects.create_user(
        correo, "ClaveSegura123", nombres=nombres, apellidos=apellidos,
        afiliacion="Universidad del Valle", pais="Colombia",
    )
    usuario.asignar_rol(Rol.Nombre.AUTOR)
    return usuario


class BusquedaYOrdenDelCatalogoTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.comite = Usuario.objects.create_user(
            "comite@ejemplo.com", "ClaveSegura123", nombres="Carolina", apellidos="Comité",
            afiliacion="Univalle", pais="Colombia",
        )
        cls.comite.asignar_rol(Rol.Nombre.COMITE)
        cls.conferencia = crear_conferencia()
        cls.linea = LineaTematica.objects.get(nombre="Sistemas Inteligentes")

        cls.ana_gomez = crear_autor("ana.gomez@ejemplo.com", "Ana", "Gómez")
        cls.ana_ruiz = crear_autor("ana.ruiz@ejemplo.com", "Ana", "Ruiz")
        cls.luis = crear_autor("luis@ejemplo.com", "Luis", "Torres")

        ahora = timezone.now()
        cls.agro = cls.crear(cls.ana_gomez, "Redes neuronales en el agro", ahora - timedelta(days=3))
        cls.vision = cls.crear(cls.ana_ruiz, "Visión artificial", ahora - timedelta(days=2),
                               estado=Articulo.Estado.EN_REVISION)
        cls.blockchain = cls.crear(cls.luis, "Blockchain en salud", ahora - timedelta(days=1))

        # Dos coautores del mismo artículo se llaman Diego: no debe salir dos veces.
        for orden, nombre in enumerate(["Diego Paz", "Diego Mora"], start=1):
            AutorArticulo.objects.create(
                articulo=cls.blockchain, nombre_completo=nombre,
                afiliacion="ICESI", correo=f"diego{orden}@externo.com", orden=orden,
            )

    @classmethod
    def crear(cls, autor, titulo, fecha, estado=Articulo.Estado.POSTULADO):
        articulo = Articulo.objects.create(
            conferencia=cls.conferencia, linea_tematica=cls.linea, autor_responsable=autor,
            titulo=titulo, resumen="Resumen.", palabras_clave="ciencia", estado=estado,
        )
        Articulo.objects.filter(pk=articulo.pk).update(fecha_postulacion=fecha)
        return articulo

    def listar(self, **parametros):
        self.client.force_authenticate(user=self.comite)
        return self.client.get(reverse("articulos:lista"), parametros)

    @staticmethod
    def ids(respuesta):
        return [fila["id"] for fila in respuesta.data["results"]]

    # -------------------------------------------------- Búsqueda por autor
    def test_busca_por_nombre_o_apellido_del_autor_responsable(self):
        casos = {
            "luis": [self.blockchain.id],                  # nombre, en minúsculas
            "gómez": [self.agro.id],                       # apellido
            "Ana": [self.vision.id, self.agro.id],         # dos autoras Ana
        }
        for texto, esperados in casos.items():
            with self.subTest(search=texto):
                self.assertEqual(self.ids(self.listar(search=texto)), esperados)

    def test_nombre_y_apellido_juntos_precisan_la_busqueda(self):
        self.assertEqual(self.ids(self.listar(search="Ana Gómez")), [self.agro.id])

    def test_busca_por_coautor_sin_repetir_el_articulo(self):
        respuesta = self.listar(search="Diego")

        self.assertEqual(respuesta.data["count"], 1)
        self.assertEqual(self.ids(respuesta), [self.blockchain.id])

    def test_la_busqueda_se_combina_con_los_filtros(self):
        respuesta = self.listar(search="Ana", estado="EN_REVISION")

        self.assertEqual(self.ids(respuesta), [self.vision.id])

    # ----------------------------------------------------------- Orden
    def test_por_defecto_del_mas_reciente_al_mas_antiguo(self):
        self.assertEqual(self.ids(self.listar()), [self.blockchain.id, self.vision.id, self.agro.id])

    def test_ordena_por_titulo_ascendente_y_descendente(self):
        alfabetico = [self.blockchain.id, self.agro.id, self.vision.id]

        self.assertEqual(self.ids(self.listar(ordering="titulo")), alfabetico)
        self.assertEqual(self.ids(self.listar(ordering="-titulo")), alfabetico[::-1])

    def test_ordena_por_varios_campos(self):
        respuesta = self.listar(ordering="estado,fecha_postulacion")

        # EN_REVISION va antes que POSTULADO; dentro de POSTULADO, el más antiguo primero.
        self.assertEqual(self.ids(respuesta), [self.vision.id, self.agro.id, self.blockchain.id])

    def test_con_titulos_iguales_desempata_por_id(self):
        gemelo = self.crear(self.luis, "Blockchain en salud", timezone.now())

        respuesta = self.listar(ordering="titulo", page_size=1)

        # El más nuevo (id mayor) primero, siempre en el mismo orden.
        self.assertEqual(self.ids(respuesta), [gemelo.id])
        self.assertEqual(self.ids(self.listar(ordering="titulo", page_size=1, page=2)), [self.blockchain.id])

    def test_un_campo_no_permitido_responde_400_con_las_opciones(self):
        for valor in ("resumen", "titulo,inventado", "-autor_responsable__correo"):
            with self.subTest(ordering=valor):
                respuesta = self.listar(ordering=valor)

                self.assertEqual(respuesta.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("Opciones: titulo, fecha_postulacion, estado", respuesta.data["ordering"][0])