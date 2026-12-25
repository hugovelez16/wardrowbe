# Despliegue en Komodo (homelab)

wardrowbe se despliega en el homelab (servidor LXC-Docker-119) con el mismo flujo que job-radar: cada push a `main` publica las imagenes en GHCR y un job dispara el webhook firmado de Komodo, que vuelve a desplegar el stack.

## Flujo

1. Push (merge de un PR) a `main`.
2. `.github/workflows/release.yml` ejecuta `publish-images`, que construye y publica `ghcr.io/hugovelez16/wardrowbe:backend-latest` y `:frontend-latest` (ademas de las etiquetas por SHA y version).
3. El job `deploy-komodo` espera a `publish-images` y hace POST al webhook de Komodo con el cuerpo `{"ref":"refs/heads/main"}` y la cabecera `X-Hub-Signature-256: sha256=<HMAC-SHA256 del cuerpo con KOMODO_SECRET>`. Komodo descarta el webhook si falta `ref`.
4. Komodo actualiza el repositorio del stack, descarga las imagenes nuevas y recrea los contenedores.

El job solo corre en `hugovelez16/wardrowbe` y en `main`, y no se solapa consigo mismo (`concurrency: deploy-komodo`).

## Compose

El stack usa `deploy/docker-compose.prod.yml`. Deriva de `docker-compose.prod.yml` con tres cambios:

- Imagenes del fork (`ghcr.io/hugovelez16/wardrowbe`), no las de Anyesh.
- Nginx publica el puerto `3090` del host.
- Las rutas de nginx son `../nginx/...`, porque el fichero vive en `deploy/`. El stack de Komodo debe clonar este repositorio y ejecutar el compose desde `deploy/`.

El fichero no contiene secretos: todos llegan como variables de entorno.

### Exposicion del puerto 3090

El contenedor `nginx` es la unica entrada al stack (frontend y backend quedan en la red interna `wardrobe_net`) y publica `3090:80` en todas las interfaces del host. Se acepta asi porque la LAN del homelab es de confianza. Consecuencias:

- Quien llegue al puerto 3090 sin pasar por el proxy de autenticacion accede a la aplicacion sin identificarse con el proxy. Si el despliegue usa forward-auth, el puerto debe quedar inaccesible salvo para el proxy (firewall del host o enlace a `127.0.0.1:3090`).
- El trafico entre el proxy y `nginx` va en HTTP plano, incluida la cabecera `X-Forward-Auth-Secret`.
- Con forward-auth, definir `FORWARD_AUTH_SECRET` y ajustar `TRUSTED_PROXY_COUNT` (ver `docs/forward-auth.md`); el compose usa `1` por defecto.

Si cambia `docker-compose.prod.yml`, hay que reflejarlo en `deploy/docker-compose.prod.yml` a mano.

## Secretos de GitHub Actions

Se crean en Settings, Secrets and variables, Actions del repositorio.

| Secreto | Uso |
|---|---|
| `KOMODO_WEBHOOK` | URL del webhook del stack en Komodo |
| `KOMODO_SECRET` | Clave con la que Komodo valida la firma HMAC |

Si falta cualquiera de los dos, el job falla con `[ERROR]`.

## Variables de Komodo

Se declaran como variables secret de Komodo con prefijo `WARDROWBE_` y el stack las mapea al nombre que espera el compose (la declaracion del stack esta en `hugovelez16/homelab-stacks`).

| Variable del compose | Obligatoria | Nota |
|---|---|---|
| `POSTGRES_PASSWORD` | si | Contrasena de PostgreSQL |
| `SECRET_KEY` | si | Clave del backend |
| `NEXTAUTH_SECRET` | si | Clave de sesion del frontend |
| `AI_BASE_URL`, `AI_API_KEY`, `AI_VISION_MODEL`, `AI_TEXT_MODEL` | segun uso | Proveedor de IA |
| `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | segun uso | Solo con OIDC |
| `APP_URL`, `NEXTAUTH_URL` | recomendada | URL publica con la que se accede |

### Puente de Claude (opcional)

El servicio `claude-bridge` expone una API compatible con OpenAI (`/v1/chat/completions`, `/v1/models` y `/health`) y la resuelve ejecutando `claude -p`. La aplicacion no cambia: solo se apunta `AI_BASE_URL` al puente. Es de uso personal: el token pertenece al propietario de la suscripcion y nadie mas debe usarlo.

Se activa con el perfil `claude-bridge` del compose (`COMPOSE_PROFILES=claude-bridge`); sin el perfil el stack arranca como antes.

| Variable | Valor | Nota |
|---|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | Token de `claude setup-token` | Obligatoria con el perfil. Variable secret de Komodo (`WARDROWBE_CLAUDE_CODE_OAUTH_TOKEN`). Nunca se versiona ni se escribe en logs |
| `AI_BASE_URL` | `http://claude-bridge:8080/v1` | Red interna del stack |
| `AI_VISION_MODEL`, `AI_TEXT_MODEL` | `sonnet` | Alias `sonnet`, `haiku`, `opus` o un id `claude-*`. Cualquier otro nombre (por ejemplo `gpt-4o`) se sustituye por `BRIDGE_DEFAULT_MODEL` |
| `AI_API_KEY` | Clave compartida opcional | El puente la exige como `Authorization: Bearer` si no esta vacia |
| `BRIDGE_MAX_CONCURRENCY` | `2` | Llamadas simultaneas a `claude -p`; el resto espera |
| `BRIDGE_TIMEOUT_SECONDS` | `120` | Tiempo maximo por llamada; si se supera responde 504. Mantenerlo por debajo de `AI_TIMEOUT` |
| `BRIDGE_DEFAULT_MODEL` | `sonnet` | Modelo cuando el pedido no es un modelo de Claude |

Garantias del puente:

- No publica ningun puerto: solo los contenedores de `wardrobe_net` lo alcanzan.
- `claude -p` se lanza con `--tools ""` (sin herramientas de escritura, shell ni red), `--setting-sources ""` y `--strict-mcp-config`, y sin persistir sesiones. El contenido de las fotos y los textos se trata como no confiable.
- Las imagenes llegan como bloques `image` en base64 por `stdin` (`stream-json`), sin ficheros temporales. Solo se aceptan `data:` URL; las URL remotas se rechazan.
- No se admite `stream: true`. El contenido de los mensajes y de las imagenes no se escribe en logs.
- Contenedor de solo lectura, sin capacidades y con usuario no root.

La imagen `ghcr.io/hugovelez16/wardrowbe:claude-bridge-latest` la publica `docker-publish.yml` junto al backend y el frontend. Antes de usarlo, el propietario confirma que los terminos de la suscripcion permiten este uso.

### CA privada para el proveedor OIDC

Si el proveedor OIDC (por ejemplo Pocket ID en `https://auth.home.internal`) usa un certificado de una CA privada, `backend` y `frontend` deben confiar en ella. El certificado raiz no se versiona: vive en el host y el compose lo monta de solo lectura en `/certs/internal-ca.pem` en ambos contenedores.

| Variable | Valor | Nota |
|---|---|---|
| `OIDC_CA_FILE` | Ruta en el host del PEM de la CA raiz | Sin definir se monta `/dev/null` y el stack arranca como antes. El fichero debe ser legible por el uid y gid de los contenedores (`PUID`/`PGID`) |
| `OIDC_CA_BUNDLE` | `/certs/internal-ca.pem` | Ruta dentro del contenedor `backend` que usa para verificar el descubrimiento y las claves JWKS del proveedor |
| `NODE_EXTRA_CA_CERTS` | `/certs/internal-ca.pem` | Ruta dentro del contenedor `frontend` que Node anade al almacen del sistema (NextAuth habla con el proveedor) |
| `OIDC_HOST` | Nombre de host del proveedor, por ejemplo `auth.home.internal` | Se inyecta en `/etc/hosts` de `backend` y `frontend` cuando el DNS de Docker no lo resuelve. Por defecto `localhost` |
| `OIDC_HOST_IP` | IP del proveedor | Pareja de `OIDC_HOST`. Por defecto `127.0.0.1` |

`OIDC_CA_BUNDLE` y `NODE_EXTRA_CA_CERTS` llegan como variables de entorno y se declaran igual que el resto (prefijo `WARDROWBE_` en Komodo). Las tres variables (`OIDC_CA_FILE`, `OIDC_CA_BUNDLE` y `NODE_EXTRA_CA_CERTS`) se definen juntas: si las dos rutas apuntan a `/certs/internal-ca.pem` sin `OIDC_CA_FILE`, el fichero montado es `/dev/null` y la verificacion falla. La verificacion TLS nunca se desactiva.

El resto de variables del compose tienen valor por defecto. Nunca se versionan valores reales.
