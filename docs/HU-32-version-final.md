# HU-32 — Carga de la versión final y copyright

## Contrato del endpoint

- **Método:** `POST`
- **Ruta:** `/api/articulos/{id}/version-final/`
- **Autenticación:** JWT en `Authorization: Bearer <access>`.
- **Rol activo:** `X-Rol-Activo: AUTOR`.
- **Autorización de objeto:** el usuario debe ser el autor responsable del artículo.
- **Formato:** `multipart/form-data`.

| Campo | Obligatorio | Restricción |
|---|---:|---|
| `pdf_final` | Sí | PDF, MIME `application/pdf`, firma `%PDF-`, máximo 10 MiB |
| `pdf_copyright` | Sí | PDF, MIME `application/pdf`, firma `%PDF-`, máximo 10 MiB |

El `{id}` es el identificador del artículo. Ambos documentos se almacenan en el
bucket privado configurado por `SUPABASE_STORAGE_BUCKET`, en carpetas separadas:
`articulos/{id}/final/` y `articulos/{id}/copyright/`. La API registra ambas
rutas en la versión `FINAL`, sin devolver las rutas internas del bucket.

El artículo debe estar en el estado interno `CON_AVAL_PRESENTACION` (etiqueta:
“Con aval para presentación”) y no debe tener una versión final registrada
previamente.

## Ejemplo

```bash
curl -X POST "https://<host>/api/articulos/42/version-final/" \
  -H "Authorization: Bearer <access>" \
  -H "X-Rol-Activo: AUTOR" \
  -F "pdf_final=@publicacion.pdf;type=application/pdf" \
  -F "pdf_copyright=@cesion.pdf;type=application/pdf"
```

## Respuestas

### `201 Created`

```json
{
  "articulo": 42,
  "version": 3,
  "tipo": "FINAL",
  "pdf_final": {"nombre": "publicacion.pdf", "tamano_bytes": 1200000},
  "pdf_copyright": {"nombre": "cesion.pdf", "tamano_bytes": 250000},
  "fecha_subida": "2026-12-08T12:00:00Z"
}
```

### Errores

- `400 Bad Request`: falta un archivo, el PDF no cumple extensión, MIME, firma
  o tamaño; el artículo no tiene el estado requerido; o ya existe versión final.
- `401 Unauthorized`: falta un token válido.
- `403 Forbidden`: el rol activo no es `AUTOR`, el usuario no tiene ese rol o
  no es el autor responsable del artículo.
- `404 Not Found`: el artículo no existe.
- `503 Service Unavailable`: Storage no está disponible. Los objetos cargados
  durante el intento se eliminan de forma compensatoria cuando es posible.
- `500 Internal Server Error`: ocurrió un error interno al registrar las
  referencias de los documentos; el mensaje no expone detalles técnicos.
