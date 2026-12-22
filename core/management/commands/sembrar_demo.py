"""
Comando: python manage.py sembrar_demo --correo tucorreo@gmail.com [--pdfs CARPETA]

Deja la aplicación lista para grabar el video de la demo (HU-44): crea los
usuarios, configura la edición y lleva 8 artículos por todo el proceso
científico, hasta el estado que necesita cada escena.

Todo pasa por la API, con las MISMAS reglas que usan las pantallas: plazos,
rúbrica, conflicto de interés, mayoría de jurados, validación de los PDF y
carga a Supabase Storage. No se escribe nada directo en la base de datos.

Antes de cambiar algo muestra qué va a hacer y pide confirmación.

  --correo  Gmail del administrador (ya debe existir con rol ADMIN). Los
            usuarios de la demo usan alias de ese correo:
            usuario+laura@gmail.com, usuario+maria@gmail.com...
  --pdfs    Carpeta del kit de la demo (1_iniciales, 2_corregidas, 3_finales).
            Sin ella, se generan PDF simples.
  --si      No pregunta (para pruebas automáticas).

Mientras corre, los correos no se envían (se guardan en memoria).
"""

import json
import os
from datetime import datetime, time, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.test.utils import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from articulos.models import Articulo
from conferencias.models import Conferencia
from core.datos_demo import (
    ARTICULOS, CLAVE_DEMO, COMENTARIO_ACEPTADO, COMENTARIO_AVAL,
    COMENTARIO_RECHAZADO, RUBRICA, SALAS, USUARIOS,
)
from core.models import LineaTematica
from revisiones.models import Revision
from usuarios.models import Rol, Usuario

ADMIN, COMITE, AUTOR = Rol.Nombre.ADMIN, Rol.Nombre.COMITE, Rol.Nombre.AUTOR


def alias(correo, clave):
    """usuario@gmail.com + "laura" -> usuario+laura@gmail.com"""
    usuario, dominio = correo.split("@")
    return f"{usuario}+{clave}@{dominio}".lower()


def pdf_simple(titulo, version):
    """PDF de una página, válido (empieza por %PDF), para cuando no hay kit."""
    texto = f"{titulo} - version {version}".encode("latin-1", "replace").decode("latin-1")
    texto = texto.replace("\\", "").replace("(", "").replace(")", "")
    contenido = f"BT /F1 11 Tf 50 750 Td ({texto}) Tj ET".encode("latin-1")
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(contenido)).encode() + b" >>\nstream\n" + contenido + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    salida = bytearray(b"%PDF-1.4\n")
    posiciones = []
    for numero, objeto in enumerate(objetos, start=1):
        posiciones.append(len(salida))
        salida += f"{numero} 0 obj\n".encode() + objeto + b"\nendobj\n"
    inicio_xref = len(salida)
    salida += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
    for posicion in posiciones:
        salida += f"{posicion:010d} 00000 n \n".encode()
    salida += f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{inicio_xref}\n%%EOF\n".encode()
    return bytes(salida)


class Command(BaseCommand):
    help = "Carga los datos de la demo del video (HU-44) usando la API."

    def add_arguments(self, parser):
        parser.add_argument("--correo", required=True, help="Gmail del administrador.")
        parser.add_argument("--pdfs", default="", help="Carpeta del kit de la demo.")
        parser.add_argument("--si", action="store_true", help="No pedir confirmación.")

    def handle(self, *args, **opciones):
        # El cliente de la API usa el host "testserver" y no debe enviar correos
        # reales mientras carga los datos.
        with override_settings(
            ALLOWED_HOSTS=["*"],
            SECURE_SSL_REDIRECT=False,
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        ):
            Demo(self, opciones).ejecutar()


class Demo:
    def __init__(self, comando, opciones):
        self.comando = comando
        self.correo = opciones["correo"].strip().lower()
        self.pdfs = opciones["pdfs"]
        self.sin_preguntar = opciones["si"]
        self.usuarios = {}
        self.articulos = {}

    # ------------------------------------------------------------ utilidades
    def decir(self, texto, estilo=None):
        self.comando.stdout.write(estilo(texto) if estilo else texto)

    def paso(self, numero, texto):
        self.decir(f"\n[{numero}/9] {texto}", self.comando.style.MIGRATE_HEADING)

    def api(self, usuario, rol, metodo, ruta, datos=None, multipart=False):
        """Llama a la API como "usuario" con el rol activo "rol"; error si no es 2xx."""
        cliente = APIClient()
        cliente.force_authenticate(user=usuario)
        llamada = getattr(cliente, metodo)
        respuesta = llamada(
            ruta, datos, format="multipart" if multipart else "json",
            HTTP_X_ROL_ACTIVO=rol,
        )
        if respuesta.status_code >= 400:
            detalle = getattr(respuesta, "data", respuesta.content)
            raise CommandError(f"{metodo.upper()} {ruta} respondió {respuesta.status_code}: {detalle}")
        return respuesta.data

    def pdf(self, carpeta, nombre, titulo, version):
        """PDF del kit si existe; si no, uno simple generado aquí."""
        ruta = os.path.join(self.pdfs, carpeta, nombre) if self.pdfs else ""
        if ruta and os.path.isfile(ruta):
            with open(ruta, "rb") as archivo:
                contenido = archivo.read()
        else:
            contenido = pdf_simple(titulo, version)
        return SimpleUploadedFile(nombre, contenido, content_type="application/pdf")

    def plazos(self, conferencia, limite_postulacion):
        self.api(self.admin, ADMIN, "patch", f"/api/conferencias/{conferencia}/",
                 {"limite_postulacion": limite_postulacion.isoformat()})

    # ------------------------------------------------------------ validaciones
    def revisar_antes_de_empezar(self):
        self.admin = Usuario.objects.filter(correo=self.correo).first()
        if self.admin is None or not self.admin.tiene_rol(ADMIN):
            raise CommandError(f"{self.correo} no existe o no tiene el rol ADMIN.")
        if self.pdfs and not os.path.isdir(self.pdfs):
            raise CommandError(f"No existe la carpeta de PDF: {self.pdfs}")

        correos = [alias(self.correo, u[0]) for u in USUARIOS]
        existentes = list(Usuario.objects.filter(correo__in=correos).values_list("correo", flat=True))
        if existentes:
            raise CommandError(
                "Ya existen usuarios de la demo (" + ", ".join(existentes) + "). "
                "Corre primero: python manage.py limpiar_datos_prueba"
            )

        self.vigente = Conferencia.objects.vigente()
        if self.vigente and self.vigente.agenda_publicada:
            raise CommandError(
                f"La edición vigente ({self.vigente.nombre}) tiene la agenda publicada. "
                "Corre primero: python manage.py limpiar_datos_prueba"
            )

    def confirmar(self):
        edicion = (
            f"se EDITA la edición vigente «{self.vigente.nombre}» (id {self.vigente.id})"
            if self.vigente else "se CREA la edición «Congreso Nexo 2027»"
        )
        self.decir("\nSe va a cargar la demo en la base de datos configurada en .env:")
        self.decir(f"  - Administrador: {self.correo}")
        self.decir(f"  - {len(USUARIOS)} usuarios con correos {alias(self.correo, '...')}")
        self.decir(f"  - Edición: {edicion}, con su rúbrica, 3 salas y la jornada")
        self.decir(f"  - {len(ARTICULOS)} artículos (A1 a A8) con sus PDF en Supabase Storage")
        self.decir(f"  - PDF: {self.pdfs or 'generados aquí (sin kit)'}")
        if self.sin_preguntar:
            return
        if input("\n¿Continuar? (si/no): ").strip().lower() not in ("si", "sí", "s"):
            raise CommandError("Cancelado: no se cambió nada.")

    # ------------------------------------------------------------ fases
    def crear_usuarios(self):
        lineas = {linea.nombre: linea.id for linea in LineaTematica.objects.all()}
        for clave, nombres, apellidos, afiliacion, roles, especialidades in USUARIOS:
            datos = self.api(self.admin, ADMIN, "post", "/api/usuarios/crear/", {
                "correo": alias(self.correo, clave), "nombres": nombres,
                "apellidos": apellidos, "afiliacion": afiliacion, "pais": "Colombia",
                "clave": CLAVE_DEMO, "roles": roles,
                "especialidades": [lineas[nombre] for nombre in especialidades],
            })
            self.usuarios[clave] = Usuario.objects.get(id=datos["id"])
            self.decir(f"  {nombres} {apellidos} · {', '.join(roles)}")

    def configurar_edicion(self):
        ahora = timezone.localtime()
        zona = ahora.tzinfo

        def fin_del_dia(dias):
            return datetime.combine((ahora + timedelta(days=dias)).date(), time(23, 59), zona)

        self.limite_revision = fin_del_dia(4)
        limite_version_final = fin_del_dia(14)
        inicio = limite_version_final.date() + timedelta(days=7)
        while inicio.weekday() != 0:  # el evento empieza un lunes
            inicio += timedelta(days=1)

        datos = {
            "nombre": "Congreso Nexo 2027",
            "fecha_inicio_evento": inicio.isoformat(),
            "fecha_fin_evento": (inicio + timedelta(days=4)).isoformat(),
            "limite_postulacion": (ahora + timedelta(hours=2)).isoformat(),
            "limite_revision": self.limite_revision.isoformat(),
            "limite_correccion": fin_del_dia(7).isoformat(),
            "limite_version_final": limite_version_final.isoformat(),
            "hora_inicio_jornada": "08:00", "inicio_almuerzo": "12:00",
            "fin_almuerzo": "14:00", "hora_fin_jornada": "18:00",
            "duracion_presentacion_min": 20,
        }
        if self.vigente:
            conferencia = self.api(self.admin, ADMIN, "patch", f"/api/conferencias/{self.vigente.id}/", datos)
        else:
            conferencia = self.api(self.admin, ADMIN, "post", "/api/conferencias/", datos)
        self.conferencia = conferencia["id"]
        self.decir(f"  {datos['nombre']}: evento del {datos['fecha_inicio_evento']} al {datos['fecha_fin_evento']}")

        self.api(self.admin, ADMIN, "put", f"/api/conferencias/{self.conferencia}/criterios/",
                 {"criterios": RUBRICA})
        self.decir("  Rúbrica de 4 criterios (100 puntos)")
        for sala in SALAS:
            self.api(self.admin, ADMIN, "post", "/api/salas/", sala)
        self.decir(f"  {len(SALAS)} salas y jornada 08:00-12:00 / 14:00-18:00, 20 min")

    def postular(self):
        lineas = {linea.nombre: linea.id for linea in LineaTematica.objects.all()}
        for datos in ARTICULOS:
            autor = self.usuarios[datos["autor"]]
            respuesta = self.api(autor, AUTOR, "post", "/api/articulos/", {
                "titulo": datos["titulo"], "resumen": datos["resumen"],
                "linea_tematica": lineas[datos["linea"]], "palabras_clave": datos["palabras"],
                "coautores": json.dumps([
                    {"nombre_completo": n, "correo": c, "afiliacion": a} for n, c, a in datos["coautores"]
                ]),
                "archivo": self.pdf("1_iniciales", f"{datos['codigo']}_inicial.pdf", datos["titulo"], "inicial"),
            }, multipart=True)
            self.articulos[datos["codigo"]] = respuesta["id"]
            self.decir(f"  {datos['codigo']} · {autor.nombres} · {datos['titulo'][:60]}…")

    def asignar(self):
        self.plazos(self.conferencia, timezone.localtime() - timedelta(minutes=1))
        self.decir("  Postulación cerrada")
        resultado = self.api(self.usuarios["laura"], COMITE, "post", "/api/revisiones/asignar-automatico/")
        asignados = resultado["resumen"]["articulos_asignados"]
        self.decir(f"  Asignación automática: {asignados} artículos con 3 jurados cada uno")

    def evaluar(self, revision, decision):
        puntajes = {"ACEPTADO": 21, "RECHAZADO": 9}[decision]
        criterios = [{"criterio": c.id, "puntaje": puntajes}
                     for c in Conferencia.objects.get(id=self.conferencia).criterios.all()]
        self.api(revision.revisor, COMITE, "post", f"/api/revisiones/{revision.id}/evaluar/", {
            "calificaciones": criterios, "decision": decision,
            "comentarios": COMENTARIO_ACEPTADO if decision == "ACEPTADO" else COMENTARIO_RECHAZADO,
        })

    def evaluaciones(self):
        self.jurado_pendiente = None
        for datos in ARTICULOS:
            articulo_id = self.articulos[datos["codigo"]]
            revisiones = list(Revision.objects.filter(articulo_id=articulo_id).select_related("revisor").order_by("id"))
            destino = datos["destino"]
            if destino == "SIN_EVALUAR":
                continue
            if destino == "RECHAZADO":
                decisiones = ["RECHAZADO", "RECHAZADO", "ACEPTADO"]
            elif destino == "DOS_DE_TRES":
                # Deja pendiente al administrador si es jurado: así evalúa en el video con su cuenta.
                revisiones.sort(key=lambda r: r.revisor_id == self.admin.id)
                self.jurado_pendiente = revisiones[-1].revisor
                revisiones = revisiones[:2]
                decisiones = ["ACEPTADO", "ACEPTADO"]
            else:
                decisiones = ["ACEPTADO"] * 3
            for revision, decision in zip(revisiones, decisiones):
                self.evaluar(revision, decision)
            estado = Articulo.objects.get(id=articulo_id).get_estado_display()
            self.decir(f"  {datos['codigo']}: {len(decisiones)} evaluaciones -> {estado}")

    def avales(self, codigo, tipo):
        articulo_id = self.articulos[codigo]
        jurados = [r.revisor for r in Revision.objects.filter(articulo_id=articulo_id).order_by("id")][:2]
        for jurado in jurados:
            self.api(jurado, COMITE, "post", f"/api/articulos/{articulo_id}/aval-{tipo}/",
                     {"decision": "OTORGADO", "comentarios": COMENTARIO_AVAL})

    def correcciones_y_avales(self):
        for datos in ARTICULOS:
            if datos["destino"] not in ("PUBLICACION", "PRESENTACION"):
                continue
            codigo, articulo_id = datos["codigo"], self.articulos[datos["codigo"]]
            autor = self.usuarios[datos["autor"]]
            self.api(autor, AUTOR, "post", f"/api/articulos/{articulo_id}/version-corregida/", {
                "archivo": self.pdf("2_corregidas", f"{codigo}_corregida.pdf", datos["titulo"], "corregida"),
            }, multipart=True)
            self.avales(codigo, "presentacion")
            self.decir(f"  {codigo}: versión corregida y 2 avales -> con aval para presentación")

    def versiones_finales_y_avales(self):
        for datos in ARTICULOS:
            if datos["destino"] != "PUBLICACION":
                continue
            codigo, articulo_id = datos["codigo"], self.articulos[datos["codigo"]]
            autor = self.usuarios[datos["autor"]]
            self.api(autor, AUTOR, "post", f"/api/articulos/{articulo_id}/version-final/", {
                "pdf_final": self.pdf("3_finales", f"{codigo}_final.pdf", datos["titulo"], "final"),
                "pdf_copyright": self.pdf("3_finales", f"{codigo}_copyright.pdf", datos["titulo"], "cesion"),
            }, multipart=True)
            self.avales(codigo, "publicacion")
            self.decir(f"  {codigo}: versión final, cesión y 2 avales -> con aval para publicación")

    def reabrir_postulacion(self):
        ahora = timezone.localtime()
        limite = datetime.combine(ahora.date(), time(23, 30), ahora.tzinfo)
        if limite < ahora + timedelta(hours=1):
            limite = ahora + timedelta(hours=2)
        self.plazos(self.conferencia, limite)
        self.decir(f"  Postulación abierta hasta {limite:%d/%m/%Y %H:%M} (para postular A9 en vivo)")

    def resumen(self):
        self.decir("\nLISTO. Estado de los artículos:", self.comando.style.SUCCESS)
        for datos in ARTICULOS:
            articulo = Articulo.objects.get(id=self.articulos[datos["codigo"]])
            self.decir(f"  {datos['codigo']} (id {articulo.id}) · {articulo.get_estado_display():28} · {datos['titulo'][:55]}…")
        self.decir(f"\nClave de todas las cuentas de la demo: {CLAVE_DEMO}")
        for clave, nombres, apellidos, *_ in USUARIOS:
            self.decir(f"  {alias(self.correo, clave):42} {nombres} {apellidos}")
        if self.jurado_pendiente:
            self.decir(
                f"\nEn el video, la 3.ª evaluación de A6 la hace: "
                f"{self.jurado_pendiente.nombres} {self.jurado_pendiente.apellidos} ({self.jurado_pendiente.correo})",
                self.comando.style.WARNING,
            )

    def ejecutar(self):
        self.revisar_antes_de_empezar()
        self.confirmar()
        fases = [
            ("Usuarios", self.crear_usuarios),
            ("Edición, rúbrica, salas y jornada", self.configurar_edicion),
            ("Postulaciones A1 a A8", self.postular),
            ("Cierre de postulación y asignación de jurados", self.asignar),
            ("Evaluaciones", self.evaluaciones),
            ("Correcciones y aval de presentación", self.correcciones_y_avales),
            ("Versiones finales y aval de publicación", self.versiones_finales_y_avales),
            ("Reabrir la postulación", self.reabrir_postulacion),
            ("Resumen", self.resumen),
        ]
        for numero, (titulo, fase) in enumerate(fases, start=1):
            self.paso(numero, titulo)
            fase()
