# Nexo · Back-end (API REST)

API de **Nexo**, el sistema de gestión científica de congresos académicos: cuentas y roles, postulación y arbitraje de artículos, avales, agenda del evento y dashboards por rol.

Proyecto del curso **Desarrollo de Software I** · Universidad del Valle · 2026-2.

| | |
|---|---|
| **API en producción** | https://nexo-api-sq3j.onrender.com · salud: [`/api/salud/`](https://nexo-api-sq3j.onrender.com/api/salud/) |
| **Documentación de la API** | Swagger UI: [`/api/docs/`](https://nexo-api-sq3j.onrender.com/api/docs/) · esquema OpenAPI: [`/api/esquema/`](https://nexo-api-sq3j.onrender.com/api/esquema/) |
| **Aplicación web** | https://nexo-chi-rust.vercel.app · [repositorio del front-end](https://github.com/jorgebelalcazar/proyecto-desarrollosoftwarei-frontend) |

> Plan gratuito de Render: tras 15 minutos sin uso, la primera petición tarda cerca de un minuto mientras el servidor se enciende.

## Calidad

- **828 pruebas automatizadas** (`python manage.py test`), en SQLite y PostgreSQL.
- **Integración continua:** GitHub Actions corre todas las pruebas en cada Pull Request.
- **Documentación OpenAPI 3** generada desde el código, sin errores ni advertencias (una prueba lo verifica).
- **98 % de cobertura** de código (sin contar migraciones ni pruebas).
- `python manage.py check --deploy` sin alertas en la configuración de producción.

## Tecnologías

| Área | Herramientas |
|---|---|
| Lenguaje y framework | Python 3.13, Django 5.2, Django REST Framework 3.18 |
| Autenticación | JWT con Simple JWT (rotación y lista negra de tokens), reCAPTCHA v2 |
| Base de datos | PostgreSQL 17 en Supabase (pruebas en SQLite en memoria) |
| Archivos | Supabase Storage (PDF privados con URL firmadas que vencen) |
| Correo | Brevo por API con `django-anymail` (en local, consola o SMTP) |
| Documentación | OpenAPI 3 con drf-spectacular y Swagger UI |
| Producción | Render, Gunicorn, WhiteNoise, GitHub Actions |

## Arquitectura

Cada módulo es una app de Django con sus modelos, serializadores, vistas, servicios y pruebas.

| App | Responsabilidad | Historias |
|---|---|---|
| `core` | Líneas temáticas, salud de la API y límites de intentos | — |
| `usuarios` | Registro, perfil, directorio y gestión de cuentas y roles | HU-01, 02, 08 a 12 |
| `autenticacion` | Login, rol activo, cierre de sesión y recuperación de clave con PIN | HU-03 a 07 |
| `conferencias` | Ediciones del congreso, plazos, rúbrica y jornada diaria | HU-13, 22, 35 |
| `articulos` | Postulación, coautores, versiones, estados, historial y avales | HU-14 a 21, 30 a 34 |
| `revisiones` | Asignación de jurados, evaluación, veredicto y cierre de plazos | HU-23 a 29, 34 |
| `agenda` | Salas, generación de la agenda (algoritmo o IA), edición y publicación | HU-35 a 40 |
| `dashboard` | Indicadores del Administrador, el Comité y el Autor | HU-41 a 43 |

**Permisos.** Todo endpoint exige sesión, salvo el registro, el login, la recuperación de clave y la salud. El rol con el que actúa el usuario se envía en el encabezado `X-Rol-Activo` (ADMIN, COMITE o AUTOR) y se valida contra los roles que tiene.

## Endpoints principales

| Ruta | Descripción |
|---|---|
| `POST /api/auth/login/` · `refresh/` · `logout/` | Sesión con JWT |
| `POST /api/auth/solicitar-pin/` · `verificar-pin/` · `confirmar-pin/` | Recuperación de clave |
| `/api/usuarios/` | Registro, perfil, directorio y gestión de cuentas |
| `/api/conferencias/` · `vigente/` · `{id}/criterios/` | Ediciones, plazos, jornada y rúbrica |
| `/api/articulos/` | Postulación, versiones, coautores, jurados, avales y deshabilitación |
| `/api/revisiones/` | Asignaciones, evaluación y asignación automática |
| `/api/salas/` · `/api/agenda/` | Salas, agenda (generar, editar, publicar y consultar) |
| `/api/dashboard/admin/` · `comite/` · `autor/` | Indicadores por rol (aceptan `?conferencia=<id>`) |

La documentación completa de los 44 endpoints (entradas, respuestas y permisos) está en **Swagger UI**, en `/api/docs/`. Para probar un endpoint protegido:

1. `POST /api/auth/login/` y copia el `access` de la respuesta.
2. **Authorize** → `jwtAuth`: pega el token; `rolActivo`: el rol con el que actúas (opcional si tienes un solo rol).
3. Abre un endpoint → **Try it out** → **Execute**.

El login pide reCAPTCHA, así que en producción es más fácil copiar el token desde el navegador (F12 → Application → Local Storage → `access_token`).

## Ejecutar en local

Requisitos: Python 3.13 y una base PostgreSQL (por ejemplo, un proyecto de Supabase).

```bash
python -m venv venv
venv\Scripts\activate            # Windows  (Linux/macOS: source venv/bin/activate)
pip install -r requirements.txt
cp .env.example .env             # completa los valores
python manage.py migrate
python manage.py runserver       # http://127.0.0.1:8000
```

**El archivo `.env` nunca se sube al repositorio.** Las claves secretas (`SECRET_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `RECAPTCHA_SECRET_KEY`, `BREVO_API_KEY`, `GEMINI_API_KEY`) solo viven en el `.env` de cada desarrollador y en las variables de Render. Las variables están descritas en `.env.example`.

## Pruebas

```bash
python manage.py test                 # todas (SQLite en memoria, sin tocar Supabase)
python manage.py test agenda -v 2     # una app
python manage.py spectacular --validate --file esquema.yml   # exporta el esquema OpenAPI
```

**Datos de la demo:** `python manage.py limpiar_datos_prueba --conservar <correo>` borra los datos de prueba (pide escribir BORRAR) y `python manage.py sembrar_demo --correo <correo> --pdfs <carpeta>` carga usuarios, edición y artículos en cada etapa del proceso, usando la API con sus mismas reglas.

**CI:** `.github/workflows/pruebas.yml` corre las pruebas en cada Pull Request y en cada push a `main`.

## Despliegue

| Pieza | Servicio | Configuración |
|---|---|---|
| API | Render (Web Service) | Build `bash build.sh` · Start `gunicorn config.wsgi:application` · Health check `/api/salud/` |
| Base de datos y archivos | Supabase | `DATABASE_URL` del *Session pooler* (IPv4) |
| Correo | Brevo | `EMAIL_BACKEND=anymail.backends.brevo.EmailBackend` y `BREVO_API_KEY` |
| Cierre de plazos (HU-34) | GitHub Actions | `.github/workflows/cerrar-plazos.yml`, todos los días a las 00:10 (Colombia) |

`build.sh` instala las dependencias, reúne los estáticos y aplica las migraciones. Con `PRODUCCION=True` se activan HTTPS, las cookies seguras, HSTS, WhiteNoise y las respuestas solo en JSON.

## Equipo

Jorge Iván Belalcázar · Carlos Delgado Rendón · Santiago Duque Magaña · Alejandro Escudero Tabares · Juan Carlos Fuentes Mosquera · Jefferson Steven Trullot · Juan Camilo Valverde

Docente: Beatriz Florián Gaviria
