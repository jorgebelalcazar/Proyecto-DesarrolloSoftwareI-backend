"""
Rutas de la autenticación. Se montan bajo /api/auth/ en config/urls.py.

La recuperación de clave tiene dos pasos: solicitar-pin/ (HU-06) y
confirmar-pin/ (HU-07). Entre los dos, el front puede usar verificar-pin/
para comprobar el PIN sin gastarlo. El cierre de sesión es logout/ (HU-05).
"""

from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView

from .views import (
    ConfirmarPinView,
    LoginView,
    LogoutView,
    SesionView,
    SolicitarPinView,
    VerificarPinView,
)

app_name = "autenticacion"

urlpatterns = [
    # POST /api/auth/login/    (HU-03)
    path("login/", LoginView.as_view(), name="login"),

    # POST /api/auth/refresh/  Vista que trae Simple JWT: recibe {"refresh": "..."}
    # y devuelve {"access": "...", "refresh": "..."}: un token de acceso nuevo
    # y, por la rotación, un token de renovación nuevo. El usado queda en la
    # lista negra, así que el front-end debe guardar el refresh nuevo.
    path("refresh/", TokenRefreshView.as_view(), name="refresh"),

    # GET  /api/auth/sesion/   Datos del usuario del token.
    path("sesion/", SesionView.as_view(), name="sesion"),

    # POST /api/auth/solicitar-pin/   (HU-06) Envía el PIN de recuperación por correo.
    path("solicitar-pin/", SolicitarPinView.as_view(), name="solicitar-pin"),

    # POST /api/auth/verificar-pin/   (HU-07) Comprueba el PIN sin gastarlo.
    path("verificar-pin/", VerificarPinView.as_view(), name="verificar-pin"),

    # POST /api/auth/confirmar-pin/   (HU-07) Verifica el PIN y cambia la clave.
    path("confirmar-pin/", ConfirmarPinView.as_view(), name="confirmar-pin"),

    # POST /api/auth/logout/   (HU-05) Cierra la sesión: el token de renovación
    # recibido pasa a la lista negra y ya no sirve en refresh/.
    path("logout/", LogoutView.as_view(), name="logout"),
]