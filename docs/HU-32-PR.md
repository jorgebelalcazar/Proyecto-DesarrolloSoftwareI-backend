# feat(articulos): carga de versión final y copyright (HU-32)

## Resumen

Implementa la carga multipart del PDF final del artículo y el formato de cesión
de derechos. La ruta requiere un artículo avalado y al autor responsable con
rol activo AUTOR. Los dos archivos se registran en una versión FINAL.

## Contrato de la API

`POST /api/articulos/{id}/version-final/`

- `Authorization: Bearer <access>`
- `X-Rol-Activo: AUTOR`
- `Content-Type: multipart/form-data`
- `pdf_final`: PDF requerido, hasta 10 MiB.
- `pdf_copyright`: PDF requerido, hasta 10 MiB.
- Respuestas: `201`, `400`, `401`, `403`, `404`, `500` y `503`.

El contrato completo y los ejemplos están en [HU-32-version-final.md](HU-32-version-final.md).

## Decisiones de diseño

- Reutiliza `VersionArticulo` y el bucket privado ya configurado.
- Guarda los documentos en `articulos/{id}/final/` y
  `articulos/{id}/copyright/`, con nombres UUID.
- Registra las dos rutas y metadatos en la misma fila; una restricción única
  impide más de una versión FINAL por artículo.
- Si falla Storage o la base de datos, elimina los objetos que alcanzó a subir.

## Impacto para el equipo

- Ejecutar la nueva migración de `articulos`.
- El frontend envía ambos archivos en la misma petición multipart y mantiene el
  encabezado de rol activo `AUTOR`.
- No agrega variables de entorno ni dependencias.

## Cómo probar

1. `python manage.py test articulos.test_version_final articulos.test_version_corregida revisiones.test_aval_presentacion`
   → 42 pruebas en OK; 1 prueba quedó omitida.
2. La suite completa no se volvió a ejecutar después del rebase. En la última
   corrida previa se intentaron 526 pruebas y hubo 5 errores por la dependencia
   `supabase` ausente en el entorno, además de 1 prueba omitida.
3. `makemigrations --check --dry-run`, `manage.py check`, `compileall` y
   `git diff --check` → OK.

## Checklist

- [x] Rama `JCV/HU-32-backend` rebasada sobre `origin/main` (`3229cf2`).
- [x] Código documentado en español.
- [x] Pruebas para caso exitoso, `401`, `403`, `400` y fallos de persistencia.
- [x] Migración incluida.
- [ ] Suite completa sin errores: bloqueada por la dependencia `supabase` ausente.
- [ ] Suite completa ejecutada después del rebase.
- [ ] Push y Pull Request: pendientes; no se hicieron durante esta resolución.
