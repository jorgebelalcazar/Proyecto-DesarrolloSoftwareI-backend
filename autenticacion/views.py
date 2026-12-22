"""
Vistas (endpoints) de la autenticación.

  POST /api/auth/login/    -> inicia sesión y entrega los tokens (HU-03).
  POST /api/auth/refresh/  -> renueva el token de acceso (vista de Simple JWT).
  GET  /api/auth/sesion/   -> devuelve los datos del usuario del token.
  POST /api/auth/solicitar-pin/ -> envía el PIN de recuperación de clave (HU-06).
  POST /api/auth/verificar-pin/ -> comprueba el PIN sin gastarlo (HU-07).
  POST /api/auth/confirmar-pin/ -> verifica el PIN y cambia la clave (HU-07).
  POST /api/auth/logout/   -> cierra la sesión: invalida el token de renovación (HU-05).
"""

from django.contrib.auth.models import update_last_login
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from core.limites import LimitarIntentosMixin
from core.openapi import MENSAJE
from usuarios.models import CodigoRecuperacion

from .excepciones import PinInvalido, ServicioCorreoNoDisponible, SesionNoValida
from .recuperacion import (
    ClaveIgualALaActual,
    CorreoNoEnviado,
    confirmar_recuperacion,
    solicitar_recuperacion,
    verificar_recuperacion,
)
from .serializers import (
    ConfirmarPinSerializer,
    LoginSerializer,
    LogoutSerializer,
    SolicitarPinSerializer,
    UsuarioSesionSerializer,
    VerificarPinSerializer,
)


# Formas de respuesta para la documentación OpenAPI (HU-44).
RESPUESTA_LOGIN = inline_serializer(
    "RespuestaLogin",
    {
        "access": serializers.CharField(),
        "refresh": serializers.CharField(),
        "usuario": UsuarioSesionSerializer(),
    },
)
RESPUESTA_PIN_SOLICITADO = inline_serializer(
    "PinSolicitado",
    {"detail": serializers.CharField(), "vigencia_minutos": serializers.IntegerField()},
)

# Respuesta única de la solicitud del PIN: es la misma exista o no el correo.
MENSAJE_PIN_SOLICITADO = (
    "Si el correo corresponde a una cuenta activa, recibirá un código de "
    "recuperación en los próximos minutos."
)


class LoginView(LimitarIntentosMixin, APIView):
    """
    POST /api/auth/login/   (HU-03)

    Inicia sesión con correo, clave y CAPTCHA.

    Respuestas:
      - 200 OK: devuelve "access", "refresh" y los datos del usuario.
      - 400 Bad Request: faltan datos o el CAPTCHA no es válido.
      - 401 Unauthorized: correo o clave incorrectos, o usuario desactivado.
      - 429 Too Many Requests: demasiados intentos desde la misma IP
        (límite "login", core/limites.py).
      - 503 Service Unavailable: Google no respondió al verificar el CAPTCHA.
    """

    # Endpoint público: quien inicia sesión todavía no tiene token.
    permission_classes = [AllowAny]

    # Límite de intentos por IP: frena a quien prueba claves una tras otra.
    throttle_scope = "login"

    # No se autentica a nadie en esta ruta. Si el front-end enviara por error
    # un token viejo o vencido, no debe impedir que el usuario inicie sesión.
    authentication_classes = []

    @extend_schema(request=LoginSerializer, responses={200: RESPUESTA_LOGIN})
    def post(self, request):
        # Paso 1: validar datos, CAPTCHA y credenciales.
        # Si algo falla, DRF responde automáticamente con 400, 401 o 503.
        serializer = LoginSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        usuario = serializer.validated_data["usuario"]

        # Paso 2: generar los tokens.
        # RefreshToken.for_user crea el token de renovación, y a partir de él
        # se obtiene el token de acceso. Ambos van firmados con la SECRET_KEY.
        refresh = RefreshToken.for_user(usuario)

        # Paso 3: registrar la fecha del último inicio de sesión (columna last_login).
        update_last_login(None, usuario)

        # Paso 4: responder con los tokens y los datos básicos del usuario.
        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "usuario": UsuarioSesionSerializer(usuario).data,
            },
            status=status.HTTP_200_OK,
        )


class SesionView(APIView):
    """
    GET /api/auth/sesion/

    Devuelve los datos del usuario dueño del token.

    Requiere autenticación: usa la configuración por defecto de settings.py
    (IsAuthenticated). Sin token, o con un token inválido, responde 401.

    El front-end lo usa al recargar la página, para recuperar los datos
    del usuario a partir del token guardado.
    """

    @extend_schema(responses=UsuarioSesionSerializer)
    def get(self, request):
        # request.user es el usuario que DRF identificó a partir del token.
        return Response(UsuarioSesionSerializer(request.user).data)


class SolicitarPinView(LimitarIntentosMixin, APIView):
    """
    POST /api/auth/solicitar-pin/   (HU-06)

    Paso 1 de la recuperación de clave: si el correo tiene una cuenta activa,
    le envía un PIN de 6 dígitos que vence en 15 minutos.

    Respuestas:
      - 200 OK: siempre el mismo mensaje, exista o no el correo, para no
        revelar qué correos están registrados.
      - 400 Bad Request: falta el correo, su formato no es válido o el
        CAPTCHA no es válido.
      - 429 Too Many Requests: demasiadas solicitudes desde la misma IP
        (límite "solicitar_pin", core/limites.py).
      - 503 Service Unavailable: Google no respondió al verificar el CAPTCHA,
        o el servidor de correo no aceptó el mensaje.
    """

    # Endpoint público: quien olvidó su clave no puede iniciar sesión.
    permission_classes = [AllowAny]
    authentication_classes = []
    
    # Límite por IP: evita llenar de correos la bandeja de otras personas.
    throttle_scope = "solicitar_pin"

    @extend_schema(request=SolicitarPinSerializer, responses={200: RESPUESTA_PIN_SOLICITADO})
    def post(self, request):
        # Paso 1: validar el correo y el CAPTCHA (400 o 503 si fallan).
        serializer = SolicitarPinSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)

        # Paso 2: generar y enviar el PIN, si corresponde.
        try:
            solicitar_recuperacion(serializer.validated_data["correo"])
        except CorreoNoEnviado:
            raise ServicioCorreoNoDisponible()

        # Paso 3: responder siempre lo mismo.
        return Response(
            {
                "detail": MENSAJE_PIN_SOLICITADO,
                "vigencia_minutos": CodigoRecuperacion.VIGENCIA_MINUTOS,
            },
            status=status.HTTP_200_OK,
        )

class VerificarPinView(LimitarIntentosMixin, APIView):
    """
    POST /api/auth/verificar-pin/   (HU-07)

    Paso intermedio opcional de la recuperación: comprueba el PIN antes de
    que el front muestre el formulario de la nueva clave. NO cambia la clave
    ni gasta el PIN; confirmar-pin lo vuelve a verificar al final.

    Para que no sirva para adivinar el PIN, comparte con confirmar-pin:
      - los 3 intentos de cada código (un error aquí cuenta allá);
      - el límite por IP (alcance "confirmar_pin", core/limites.py);
      - el mismo mensaje de error, sin importar la causa.

    Respuestas:
      - 200 OK: el PIN es correcto y sigue vigente.
      - 400 Bad Request:
          * PIN que no son 6 dígitos o correo inválido: error en el campo;
          * PIN que no sirve: "El código no es válido o ya venció..." en
            "detail", el mismo mensaje de confirmar-pin.
      - 429 Too Many Requests: demasiados intentos desde la misma IP.
    """

    # Endpoint público: quien recupera su clave no puede iniciar sesión.
    permission_classes = [AllowAny]
    authentication_classes = []

    # El mismo alcance que confirmar-pin: los dos endpoints suman al mismo límite.
    throttle_scope = "confirmar_pin"

    @extend_schema(request=VerificarPinSerializer, responses={200: MENSAJE})
    def post(self, request):
        # Paso 1: validar el formato (400 por campo si falla; no gasta intentos).
        serializer = VerificarPinSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        datos = serializer.validated_data

        # Paso 2: comprobar el PIN sin gastarlo.
        if not verificar_recuperacion(datos["correo"], datos["pin"]):
            raise PinInvalido()

        return Response(
            {"detail": "El código es válido. Ya puede escribir su nueva clave."},
            status=status.HTTP_200_OK,
        )

class ConfirmarPinView(LimitarIntentosMixin, APIView):
    """
    Paso 2 de la recuperación de clave: verifica el PIN que llegó por correo
    y, si es válido, cambia la clave. El PIN queda usado y no sirve otra vez.

    Al cambiar la clave se cierran todas las sesiones abiertas de la cuenta,
    en cualquier dispositivo: sus tokens dejan de servir de inmediato.

    Respuestas:
      - 200 OK: la clave se cambió y se cerraron las sesiones anteriores; el
                usuario ya puede iniciar sesión con la nueva clave.
      - 400 Bad Request:
          * datos con formato inválido (PIN que no son 6 dígitos, clave débil,
            claves que no coinciden): error en el campo correspondiente;
          * PIN correcto, pero la nueva clave es igual a la actual: error en
            "clave". El PIN no se gasta y se puede intentar con otra clave;
          * PIN que no sirve: "El código no es válido o ya venció..." en
            "detail", el mismo mensaje sin importar la causa.
      - 429 Too Many Requests: demasiados intentos desde la misma IP
            (límite "confirmar_pin", core/limites.py).

    No pide CAPTCHA: cada PIN admite solo 3 intentos y vence a los 15 minutos,
    y para obtener un PIN ya hay que pasar el CAPTCHA del paso 1 (HU-06).
    """

    # Endpoint público: quien recupera su clave no puede iniciar sesión.
    permission_classes = [AllowAny]
    authentication_classes = []

    # Límite por IP, además de los 3 intentos de cada PIN: frena a quien
    # pide PIN tras PIN para probar combinaciones.
    throttle_scope = "confirmar_pin"

    @extend_schema(request=ConfirmarPinSerializer, responses={200: MENSAJE})
    def post(self, request):
        # Paso 1: validar el formato (400 por campo si falla; no gasta intentos).
        serializer = ConfirmarPinSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        datos = serializer.validated_data

        # Paso 2: verificar el PIN y cambiar la clave.
        try:
            clave_cambiada = confirmar_recuperacion(datos["correo"], datos["pin"], datos["clave"])
        except ClaveIgualALaActual:
            raise ValidationError({"clave": ["La nueva clave no puede ser igual a la actual."]})
        if not clave_cambiada:
            raise PinInvalido()

        # Paso 3: confirmar el cambio.
        return Response(
            {"detail": "La clave se cambió correctamente. Ya puede iniciar sesión."},
            status=status.HTTP_200_OK,
        )


class LogoutView(APIView):
    """
    POST /api/auth/logout/   (HU-05)

    Cierra la sesión: pone el token de renovación en la lista negra de
    Simple JWT. Desde ese momento ese token ya no sirve para pedir tokens
    de acceso nuevos en /api/auth/refresh/.

    Entrada (JSON): {"refresh": "<token de renovación>"}

    Respuestas:
      - 204 No Content:   sesión cerrada (sin cuerpo).
      - 400 Bad Request:  no se envió el campo "refresh".
      - 401 Unauthorized: el token no sirve: mal formado, vencido, ya
                          cerrado o es un token de acceso.

        
    El token de acceso de esta sesión NO se puede invalidar uno por uno: es
    un JWT sin estado y el servidor no guarda una lista de ellos. Por eso
    dura poco (30 minutos, SIMPLE_JWT en settings.py) y el front-end debe
    borrarlo al cerrar sesión. (Al cambiar la clave, en cambio, se invalidan
    todos a la vez: ver autenticacion/tokens.py.)

    Se cierra SOLO la sesión de ese token: si el usuario inició sesión en
    otro dispositivo, esa otra sesión sigue abierta.
    """

    # Igual que /api/auth/refresh/: la credencial es el token de renovación,
    # no el token de acceso. Así el usuario puede cerrar sesión aunque su
    # token de acceso ya haya vencido (por ejemplo, tras 30 minutos sin uso).
    permission_classes = [AllowAny]

    # No se lee el encabezado Authorization: un token de acceso vencido o
    # inválido no debe impedir que el usuario cierre su sesión.
    authentication_classes = []

    @extend_schema(request=LogoutSerializer, responses={204: None})
    def post(self, request):
        # Paso 1: validar que llegue el campo "refresh" (400 si falta).
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 2: ponerlo en la lista negra.
        # RefreshToken(...) verifica la firma, el vencimiento, el tipo de
        # token y que no esté ya en la lista negra. Si algo falla lanza
        # TokenError; se atrapa SOLO ese error, para no ocultar fallos
        # distintos (por ejemplo, de la base de datos) como si fueran un 401.
        try:
            RefreshToken(serializer.validated_data["refresh"]).blacklist()
        except TokenError:
            raise SesionNoValida()

        # Paso 3: 204 = la operación se hizo y no hay nada que devolver.
        return Response(status=status.HTTP_204_NO_CONTENT)