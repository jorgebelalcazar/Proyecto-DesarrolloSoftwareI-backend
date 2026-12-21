"""
Correos que el sistema le envía al autor sobre su artículo.

  - HU-21: aviso de que el Comité retiró (deshabilitó) su artículo, con el motivo.

Las plantillas están en articulos/templates/articulos/. Cada correo va en
texto plano y en HTML: el cliente de correo muestra el que pueda.
"""

import logging

from anymail.exceptions import AnymailError
from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone

logger = logging.getLogger(__name__)


def avisar_deshabilitacion(articulo):
    """
    Le avisa al autor responsable que su artículo fue deshabilitado (HU-21).

    El correo trae el título, la edición, la fecha y el motivo que escribió
    el Comité, para que el autor sepa por qué salió de la conferencia.

    Se llama DESPUÉS de guardar la deshabilitación. Si el servidor de correo
    falla, NO se deshace nada: el retiro ya es definitivo y queda en el
    historial. El error se registra en el log del servidor y la función
    devuelve False, para que la respuesta le diga al Comité que el aviso no
    salió y pueda contactar al autor por otro medio.

    Devuelve True si el correo se envió y False si no.
    """
    autor = articulo.autor_responsable
    contexto = {
        "nombres": autor.nombres,
        "titulo": articulo.titulo,
        "conferencia": articulo.conferencia.nombre,
        "fecha": timezone.localtime(articulo.fecha_deshabilitacion),
        "motivo": articulo.motivo_deshabilitacion,
    }

    try:
        send_mail(
            subject="Nexo · Tu artículo fue retirado de la conferencia",
            message=render_to_string("articulos/correo_deshabilitacion.txt", contexto),
            html_message=render_to_string("articulos/correo_deshabilitacion.html", contexto),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[autor.correo],
        )
    except (OSError, AnymailError) as error:
        # OSError cubre los fallos de red y del servidor SMTP (smtplib los
        # hereda). AnymailError, los rechazos de Brevo en producción, como un
        # remitente sin verificar o una clave de API inválida (HU-44).
        logger.error(
            "No fue posible avisar al autor %s que el artículo %s fue deshabilitado: %s",
            autor.correo, articulo.id, error,
        )
        return False
    return True