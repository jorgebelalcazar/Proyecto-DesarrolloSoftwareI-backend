"""
Comando: python manage.py limpiar_datos_prueba --conservar correo1@x.com[,correo2@y.com]

Borra los datos de prueba del desarrollo para empezar la demo limpia (HU-44):
  - todos los artículos, con sus versiones (también los PDF de Supabase
    Storage), coautores, historial, revisiones, calificaciones y avales;
  - la agenda (sesiones y presentaciones), las salas, las rúbricas y las
    ediciones de la conferencia;
  - todos los usuarios, menos los correos de --conservar y los superusuarios.

No toca los catálogos (roles y líneas temáticas) ni las migraciones.

Muestra primero qué va a borrar y pide escribir BORRAR para continuar:
no se puede deshacer. --si omite la pregunta (solo para pruebas).
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from agenda.models import Presentacion, Sala, Sesion
from articulos.almacenamiento import eliminar_pdf_articulo
from articulos.models import Articulo, VersionArticulo
from conferencias.models import Conferencia, CriterioEvaluacion
from revisiones.models import Aval, Calificacion, Revision
from usuarios.models import Usuario


class Command(BaseCommand):
    help = "Borra los datos de prueba (artículos, ediciones y usuarios) antes de la demo."

    def add_arguments(self, parser):
        parser.add_argument(
            "--conservar", required=True,
            help="Correos de los usuarios que se conservan, separados por coma.",
        )
        parser.add_argument("--si", action="store_true", help="No pedir confirmación.")

    def handle(self, *args, **opciones):
        conservar = {c.strip().lower() for c in opciones["conservar"].split(",") if c.strip()}
        encontrados = set(Usuario.objects.filter(correo__in=conservar).values_list("correo", flat=True))
        faltan = conservar - encontrados
        if faltan:
            raise CommandError("No existen estos usuarios: " + ", ".join(sorted(faltan)))

        usuarios = Usuario.objects.exclude(Q(correo__in=conservar) | Q(is_superuser=True))
        rutas = [
            ruta
            for par in VersionArticulo.objects.values_list("ruta_pdf", "ruta_copyright")
            for ruta in par
            if ruta
        ]

        self.stdout.write("Se va a BORRAR de la base de datos configurada en .env:")
        self.stdout.write(f"  - {Articulo.objects.count()} artículos y {len(rutas)} PDF (también en Supabase Storage)")
        self.stdout.write(f"  - {Revision.objects.count()} revisiones de jurados y sus avales")
        self.stdout.write(f"  - {Sesion.objects.count()} sesiones de agenda y {Sala.objects.count()} salas")
        self.stdout.write(f"  - {Conferencia.objects.count()} ediciones de la conferencia")
        self.stdout.write(f"  - {usuarios.count()} usuarios:")
        for usuario in usuarios.order_by("correo"):
            estado = "activo" if usuario.activo else "dado de baja"
            self.stdout.write(f"      {usuario.correo} ({estado})")
        self.stdout.write("Se conservan: " + ", ".join(sorted(conservar)) + " y los superusuarios.")

        if not opciones["si"]:
            if input("\nEsto no se puede deshacer. Escribe BORRAR para continuar: ").strip() != "BORRAR":
                raise CommandError("Cancelado: no se borró nada.")

        # Las tablas se vacían de las hojas hacia la raíz: varias relaciones
        # son PROTECT (un artículo con revisiones no se deja borrar).
        with transaction.atomic():
            Presentacion.objects.all().delete()
            Sesion.objects.all().delete()
            Aval.objects.all().delete()
            Calificacion.objects.all().delete()
            Revision.objects.all().delete()
            Articulo.objects.all().delete()  # versiones, coautores e historial en cascada
            Sala.objects.all().delete()
            CriterioEvaluacion.objects.all().delete()
            Conferencia.objects.all().delete()
            borrados = usuarios.count()
            usuarios.delete()

        # Los PDF se borran del bucket al final: si la base de datos fallara,
        # no se pierden archivos de registros que siguen existiendo.
        sin_borrar = 0
        for ruta in rutas:
            try:
                eliminar_pdf_articulo(ruta)
            except Exception:  # sin conexión o archivo ya inexistente
                sin_borrar += 1

        self.stdout.write(self.style.SUCCESS(f"\nListo: se borraron los datos de prueba y {borrados} usuarios."))
        if sin_borrar:
            self.stdout.write(self.style.WARNING(f"{sin_borrar} PDF no se pudieron borrar del bucket (quedan huérfanos)."))
