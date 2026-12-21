#!/usr/bin/env bash
# Script de construcción de Render (HU-44). Render lo ejecuta en cada despliegue.
#
#   Build Command:  bash build.sh
#   Start Command:  gunicorn config.wsgi:application
#
# set -o errexit: si un paso falla, el despliegue se detiene y no se publica
# una versión a medias (por ejemplo, con migraciones sin aplicar).
set -o errexit

# 1. Instalar las dependencias exactas del proyecto.
pip install -r requirements.txt

# 2. Reunir los estáticos (CSS del panel /admin/) en staticfiles/ para WhiteNoise.
python manage.py collectstatic --no-input

# 3. Aplicar las migraciones pendientes en la base de datos de Supabase.
python manage.py migrate --no-input