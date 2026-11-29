"""
Reglas compartidas para elegir jurados de un artículo (HU-25 y HU-26).

La asignación automática (HU-25) y la manual (HU-26) deben aplicar
exactamente las mismas reglas. Por eso viven aquí, en un solo lugar:
  - cuántos jurados lleva cada artículo;
  - quién puede ser jurado: un miembro ACTIVO del Comité Científico;
  - quién tiene conflicto de interés con el artículo: su autor responsable
    y sus coautores (HU-25, criterio 3).
"""

from usuarios.models import Rol, Usuario

# Cada artículo se evalúa con exactamente 3 jurados (HU-25 y HU-26, criterio 1).
JURADOS_POR_ARTICULO = 3


def miembros_del_comite():
    """
    Usuarios que pueden ser jurados: rol Comité Científico y cuenta activa.

    Un usuario desactivado (HU-12) no puede iniciar sesión, así que tampoco
    podría evaluar: no se le asignan artículos.
    """
    return (
        Usuario.objects.filter(roles__nombre=Rol.Nombre.COMITE, activo=True)
        .distinct()
        .order_by("id")
    )


def correos_en_conflicto(articulo):
    """
    Correos de quienes firman el artículo: el autor responsable y sus coautores.

    Se comparan por correo y en minúsculas, porque los coautores (HU-15) no
    son usuarios del sistema: solo se registran con su nombre, afiliación y
    correo. "Ana@Univalle.edu.co" y "ana@univalle.edu.co" son la misma persona.
    """
    correos = {articulo.autor_responsable.correo.lower()}
    correos.update(c.lower() for c in articulo.coautores.values_list("correo", flat=True))
    return correos


def tiene_conflicto(usuario, articulo, correos=None):
    """
    Indica si el usuario no puede evaluar el artículo porque lo firma (HU-25, criterio 3).

    "correos" permite pasar el resultado de correos_en_conflicto() ya
    calculado, para no consultarlo de nuevo por cada candidato.
    """
    if usuario.id == articulo.autor_responsable_id:
        return True
    correos = correos if correos is not None else correos_en_conflicto(articulo)
    return usuario.correo.lower() in correos