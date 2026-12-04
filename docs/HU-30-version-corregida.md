# HU-30: cargar versión corregida

## Contrato de API

- **Método:** `POST`
- **Ruta:** `/api/articulos/{id}/version-corregida/`
- **Autenticación:** `Authorization: Bearer <token>`
- **Rol activo:** `X-Rol-Activo: AUTOR`
- **Contenido:** `multipart/form-data`
- **Identificador:** `id` entero del artículo en la ruta.
- **Archivo:** campo obligatorio `archivo`; MIME `application/pdf`, firma inicial `%PDF-`, tamaño entre 1 byte y 10 MiB (10 × 1024 × 1024 bytes).
- **Acceso:** solo el autor responsable del artículo, con rol activo AUTOR. El artículo debe estar `APROBADO` (estado que el enunciado funcional llama “ACEPTADO”) y la fecha actual debe ser menor o igual a `conferencia.limite_correccion`.

Ejemplo:

```bash
curl -X POST "https://<servidor>/api/articulos/42/version-corregida/" \
  -H "Authorization: Bearer <token>" \
  -H "X-Rol-Activo: AUTOR" \
  -F "archivo=@articulo-corregido.pdf;type=application/pdf"
```

### Respuesta exitosa

`201 Created` devuelve los campos públicos de `VersionArticuloSerializer`:

```json
{
  "id": 91,
  "articulo": 42,
  "tipo": "CORRECCION",
  "tipo_nombre": "Corrección",
  "numero": 3,
  "nombre_archivo": "articulo-corregido.pdf",
  "tamano_bytes": 153600,
  "fecha_subida": "2026-12-04T10:30:00-05:00"
}
```

La ruta de Storage no se expone. Las descargas siguen el mecanismo del historial de versiones, que firma enlaces temporales para el bucket privado `SUPABASE_STORAGE_BUCKET` (por defecto, `articulos`). El archivo se guarda bajo `articulos/<id>/<uuid>.pdf`.

### Errores

| Estado | Motivo |
|---|---|
| `400` | Archivo ausente, vacío, MIME o firma inválidos, tamaño mayor a 10 MiB, artículo no aprobado o plazo vencido. |
| `401` | Token ausente o inválido. |
| `403` | Rol activo distinto de AUTOR o usuario que no es el autor responsable. |
| `404` | El artículo no existe. |
| `503` | Supabase Storage no disponible. |

## Validación para el frontend

El cliente puede replicar con Zod que `archivo` sea obligatorio, que `file.type` sea `application/pdf` y que `file.size <= 10 * 1024 * 1024`. La API vuelve a validar el MIME, el tamaño real y la firma del archivo; la validación del navegador no sustituye la del servidor.

## Persistencia y despliegue

Se reutiliza `Articulo`, `VersionArticulo`, `subir_pdf_articulo` y `eliminar_pdf_articulo`. La nueva fila usa tipo `CORRECCION`, conserva la numeración única de todas las versiones del artículo y registra nombre, tamaño y fecha. La tabla actual no tiene campo para el usuario que subió una versión, por lo que no se almacena ese dato. No se necesita migración. La subida usa el bucket privado y las variables ya definidas en `.env.example`: `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` y `SUPABASE_STORAGE_BUCKET`. Si el guardado en base de datos falla después de cargar el archivo, el servicio intenta borrar únicamente el objeto recién creado.

Las pruebas mockean Supabase. Para desplegar, el entorno debe tener instalados los paquetes de `requirements.txt` y las variables Supabase ya configuradas. No se requieren dependencias nuevas.
