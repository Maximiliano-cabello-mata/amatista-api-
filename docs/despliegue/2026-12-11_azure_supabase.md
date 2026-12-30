# Despliegue en Azure Container Apps + Supabase (desde el 11 dic 2026)

Sustituye al despliegue en la VM de Oracle (`despliegue/`, systemd, Caddy). El
gratuito de Oracle terminó y la VM se eliminó; la base no tenía datos que
conservar, así que se empezó vacía.

## Piezas

| Pieza | Dónde |
|---|---|
| Base | Supabase, proyecto `mgizmwlrljcsfiwwocbw` (ca-central-1), esquema privado `amatista` |
| Usuario de la API | `amatista_api`: solo `SELECT/INSERT/UPDATE/DELETE` en `amatista`, `search_path=amatista`, máx. 20 conexiones |
| Imagen | `ghcr.io/maximiliano-cabello-mata/amatista-api:<sha>` (workflow [`imagen.yml`](../../.github/workflows/imagen.yml)) |
| API | Container App `amatista-api`, grupo `amatista`, en el entorno `g7b-env-laboratorio-jobs-v3` (westus2) |
| Dominio | `api.amatista-3dt.tech`: CNAME a la Container App, **sin proxy** de Cloudflare, certificado administrado de Azure |

La suscripción Azure for Students solo admite **un** entorno de Container Apps
normal, y los entornos *Express* no aceptan dominios propios; por eso la API
comparte el entorno de G7B (sin tocar sus jobs).

## Base de datos

- DDL: [`backend/sql/postgresql/001_esquema.sql`](../../backend/sql/postgresql/001_esquema.sql),
  generado desde los modelos con `herramientas/migrar.py ddl`.
- Purga diaria con `pg_cron`: [`002_purga_diaria.sql`](../../backend/sql/postgresql/002_purga_diaria.sql)
  (job `amatista-purga-diaria`, 09:15 UTC).
- El esquema `public` es del canon de Amatista IA: no tocarlo.
- Conexión por el **Session pooler** (puerto 5432). El transaction pooler (6543)
  rompe el `SET search_path` por conexión.

```
DATABASE_URL=postgresql+psycopg://amatista_api.<ref>:<contraseña>@aws-1-ca-central-1.pooler.supabase.com:5432/postgres
DB_ESQUEMA=amatista
```

Después de crear las tablas, cargar contenido:

```bash
python herramientas/contenido.py importar
python herramientas/practicas.py --revisar
```

## Container App

0.25 vCPU, 0.5 GiB, réplicas mín. 1 / máx. 1 (el límite de peticiones vive en
memoria). Ingreso externo al puerto 8000.

Secretos (`az containerapp secret set`): `database-url`, `secreto-firma` y, si
hay, `brevo-api-key`. Variables:

| Variable | Valor |
|---|---|
| `DATABASE_URL` | `secretref:database-url` |
| `AMATISTA_SECRETO_FIRMA` | `secretref:secreto-firma` |
| `DB_ESQUEMA` | `amatista` |
| `DB_POOL` / `DB_POOL_EXTRA` | `3` / `2` |
| `AMATISTA_PROXY_CONFIABLE` | `1` (la última entrada de `X-Forwarded-For` la pone Azure) |
| `CORS_ORIGINS`, `AMATISTA_URL_PWA` | `https://amatista-3dt.tech` |
| `AMATISTA_URL_API` | `https://api.amatista-3dt.tech` |
| `AMATISTA_OCULTAR_DOCS` | `1` |
| `GOOGLE_CLIENT_ID` | el de la web |

Cola del diseñador 3D (en uso desde el 30-dic-2026; ver [`docs/api`](../api/README.md)): `AMATISTA_DISENADOR=1`,
`AMATISTA_DISENADOR_NODOS` (`github:<sha256>`), `AMATISTA_DISENADOR_GITHUB` y
`AMATISTA_DISENADOR_GITHUB_TOKEN` (`secretref:github-cola`). Para apagarla basta con quitar la primera.

## Actualizar

1. Fusionar a `main`: el workflow publica `:<sha>` y `:latest`.
2. `az containerapp update -n amatista-api -g amatista --image ghcr.io/maximiliano-cabello-mata/amatista-api:<sha>`
3. Comprobar `https://api.amatista-3dt.tech/api/salud` → `{"estado":"ok","motor":"postgresql"}`.

Si un cambio agrega tablas, aplicar antes el DDL nuevo en Supabase
(los privilegios por defecto ya dan acceso a `amatista_api`).

## Dominio

En Cloudflare:

| Tipo | Nombre | Contenido | Proxy |
|---|---|---|---|
| CNAME | `api` | FQDN de la Container App | DNS only |
| TXT | `asuid.api` | `customDomainVerificationId` de la app | — |

Luego `az containerapp hostname add` y `hostname bind --validation-method CNAME`.
Azure renueva el certificado solo. Con el proxy naranja, Azure no puede
renovarlo y el límite de peticiones vería IPs de Cloudflare.
