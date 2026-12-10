"""
Comando: python manage.py cerrar_plazos   (HU-34)

Pasa a NO_SELECCIONADO los artículos cuyo plazo de corrección o de versión
final ya venció sin la entrega que les tocaba. Es la parte AUTOMÁTICA de la
HU-34: en el servidor se programa para que corra solo (por ejemplo, cada hora
con cron o con el programador de tareas del despliegue).

El cambio queda en el historial con el motivo y SIN usuario: lo hizo el sistema.
Se puede ejecutar las veces que sea; nunca cierra dos veces el mismo artículo.
"""

from django.core.management.base import BaseCommand

from revisiones.no_seleccionado import cerrar_plazos_vencidos


class Command(BaseCommand):
    help = (
        "Pasa a NO_SELECCIONADO los artículos con el plazo de corrección o de "
        "versión final vencido sin entrega (HU-34)."
    )

    def handle(self, *args, **opciones):
        resultado = cerrar_plazos_vencidos(usuario=None)

        for articulo in resultado["no_seleccionados"]:
            self.stdout.write(f"  #{articulo['id']} {articulo['titulo']}: {articulo['motivo']}")

        cerrados = len(resultado["no_seleccionados"])
        self.stdout.write(self.style.SUCCESS(
            f"{cerrados} artículo(s) pasaron a NO_SELECCIONADO "
            f"de {resultado['candidatos']} con el plazo vencido."
        ))