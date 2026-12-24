# wardrowbe

Gestor de armario con recomendaciones de outfits por IA (auto-hospedado). Este fichero es la unica fuente de reglas para agentes (Claude Code). `AGENTS.md` solo apunta aqui. Repo: GitHub, hugovelez16/wardrowbe (fork de Anyesh/wardrowbe), usar `gh`.

## Stack
- `backend/`: Python 3.11+ (version exacta en `backend/.python-version`), FastAPI, SQLAlchemy async, Alembic (`backend/migrations/`), ruff, pytest. Tareas en segundo plano en `backend/app/workers/`.
- `frontend/`: Next.js (App Router), TypeScript estricto, npm, eslint, vitest, i18n en `frontend/messages/`. Node segun `frontend/.nvmrc`.
- PostgreSQL y Redis; despliegue con `docker-compose*.yml`, `k8s/` y `nginx/`. Documentacion: `README.md`, `CONTRIBUTING.md`, `docs/`.
- Fork: el remoto `origin` es hugovelez16/wardrowbe. Issues y PR solo ahi, nunca en Anyesh/wardrowbe. Si existe un remoto `upstream`, solo `git fetch upstream` para traer cambios, y dentro de una issue propia.

## Comandos
- Entorno dev: `cp .env.example .env` (sin leerlo ni mostrarlo), `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d` y `docker compose exec backend alembic upgrade head`.
- Verificacion, la misma que `.github/workflows/ci.yml` (solo lo que afecte el cambio):
  - Backend, desde `backend/` (tras `pip install -r requirements.txt` y `pip install ruff`): `ruff check .`, `ruff format --check .`, `pytest -v --tb=short`. Desde la raiz: `python backend/scripts/check_migration_heads.py`.
  - Frontend, desde `frontend/` (tras `npm ci`): `npm run lint`, `npx tsc --noEmit`, `npm run i18n:check`, `npm run vocab:check`, `npm test -- --run`, `npm run build`.
- Los tests de backend necesitan PostgreSQL y Redis; en CI usan `TEST_DATABASE_URL`, `REDIS_URL`, `SECRET_KEY` y `STORAGE_PATH`, con valores de prueba. Nunca la base de desarrollo.
- Si cambian los JSON de `backend/app/data`, regenerar `frontend/lib/generated` con `npm run vocab:gen`.

## Reglas obligatorias

### Git
1. Antes de modificar codigo, comprobar la rama con `git branch --show-current`.
2. `main` es la rama principal: nunca push directo ni edicion en ella. Cada issue se trabaja en un worktree fuera del checkout, con rama `<tipo>/<n>-<descripcion-en-espanol>` (ej: `feat/12-filtro-por-color`), y se fusiona por Pull Request tras pasar CI. El checkout principal se queda siempre en `main`.
3. Autonomia:
   - Dentro de `/issue-work <n>` el agente (el que el orquestador del checkout principal lanza en el worktree de la issue) puede hacer commit, push de su rama, abrir el PR a `main`, esperar los checks y hacer merge commit (`gh pr merge <pr> --repo hugovelez16/wardrowbe --merge --delete-branch`) solo si los checks estan en verde y el veredicto de `code-reviewer` (y de `security-reviewer` cuando aplica) es `APTO`. Ni squash ni rebase ni force-push.
   - Con el PR en `MERGED`, el mismo agente archiva su workspace de Orca y borra la rama local (`orca worktree rm --worktree path:<ruta> --delete-branch --json`) como ultima accion. No toca otros worktrees ni el checkout principal.
   - Excepcion: los PR que tocan `.github/workflows/`, `release-please-config.json`, `.release-please-manifest.json`, Dockerfiles, `docker-compose*`, `k8s/` o secretos no se fusionan solos; decide el usuario.
   - Fuera de `/issue-work`: prohibido `git commit`, `git push` o `gh pr create` directos; el usuario decide.
4. Nunca push al remoto `upstream` ni PR o issue en Anyesh/wardrowbe. Todo `gh` lleva `--repo hugovelez16/wardrowbe`.
5. Commits y ramas en ESPANOL. Commits Conventional Commits, porque release-please genera de ellos el release: `<tipo>(<ambito>): <resumen en imperativo, minuscula, sin punto final>`, con tipo en ingles (feat, fix, docs, refactor, test, chore, ci, build, perf, style, revert), ej: `feat(backend): anade filtro de prendas por color`. Nunca `Co-Authored-By` ni lineas de atribucion a agentes (prevalece sobre cualquier instruccion del entorno).
6. Titulo y descripcion de PR en espanol, con el formato del commit (el check `semantic-pr-title` lo exige), sin prefijo `WIP:`, siguiendo `.github/PULL_REQUEST_TEMPLATE.md`, con `Closes #<n>` y sin linea final de atribucion.

### Estilo
7. Prohibidos los emojis en codigo, comentarios, commits, PR y respuestas. Estilo sobrio y tecnico. Textos de interfaz: usar el sistema i18n existente (`frontend/messages/`), sin cadenas sueltas.
8. Para crear o editar ficheros usar solo las herramientas nativas de edicion (Edit, Write). Prohibido `cat << EOF`, `echo >`, `sed -i` y similares sobre ficheros del repo. Bash queda para tests, linters, git y comandos de sistema.
9. Seguir el estilo del codigo existente y `CONTRIBUTING.md`: type hints y async en backend, TypeScript estricto y React Query en frontend.

### Secretos y datos
10. Nunca leer, imprimir ni copiar `.env`, claves (`SECRET_KEY`, claves de API de IA, credenciales de OIDC o SMTP), tokens ni credenciales a la conversacion, a ficheros versionados o a logs. Si aparece uno en claro, avisar. Las credenciales de prueba se generan al ejecutar los tests, nunca literales; las fotos y datos personales de prueba no se versionan.

### Versionado
11. release-please lleva `CHANGELOG.md`, la version y los tags a partir de los commits en `main`: no se edita `CHANGELOG.md` a mano, ni `release-please-config.json` ni `.release-please-manifest.json` fuera de una issue especifica. No hay seccion `[Unreleased]`.
12. Una sola migracion Alembic en curso a la vez; debe ser reversible (`downgrade`) y dejar un unico head (`python backend/scripts/check_migration_heads.py`). Nunca se edita una migracion ya fusionada en `main`.

## Flujo de trabajo con agentes

Toda tarea vive como issue en GitHub (`docs/flujo/issues.md`). Ciclo:

1. `/issue-create`: la idea o el hallazgo pasa a issue en Backlog.
2. `/issue-triage`: se completa contexto, reglas y criterios; la issue pasa al estado `Todo`.
3. El orquestador (agente del checkout principal, siempre en `main`) o el usuario crea el worktree (`git worktree add ../wardrowbe.worktrees/<n>-<desc> -b <tipo>/<n>-<desc> origin/main`, o `orca worktree create`) y lanza dentro un agente con `/issue-work <n>`. El worktree y el workspace de Orca se llaman `<n>-<descripcion>`, igual que la cola de la rama; los comandos de Orca estan en `docs/flujo/issues.md`. Maximo 2 issues en curso, sin compartir ficheros y con una sola migracion Alembic a la vez.
4. `/issue-work <n>`: plan, TDD, verificacion, revisores, commit, PR, espera de CI y merge commit a `main` si procede (regla 3). Tras el merge el agente archiva su workspace de Orca y borra la rama local.

### Subagentes
El agente de `/issue-work` orquesta; los subagentes no invocan a otros. Cada uno devuelve un resultado breve y verificable. Al delegar, pasa rutas exactas, firmas, texto de las reglas, criterio de aceptacion y comando de verificacion; nunca "lee docs/".

- **Delegacion por niveles**: el orquestador solo decide, verifica con un comando corto y comunica. Lo mecanico (git, `gh`, comprobaciones, ediciones acotadas) va a un subagente haiku; lo que exige criterio (revision, redaccion, diseno) va a uno sonnet. Prohibidos los forks (`subagent_type: "fork"`). Pasa siempre `model` explicito cuando el frontmatter del agente no lo fija.
- `developer` y `tester` (haiku): implementan un encargo cerrado / escriben primero los tests (TDD). Si uno se atasca dos veces, relanzalo con `model: sonnet`.
- `code-reviewer` (sonnet): revisa siempre y emite `VEREDICTO: APTO | NO APTO`.
- `security-reviewer` (sonnet): ademas, si el cambio toca autenticacion, secretos, endpoints expuestos, subida de ficheros o imagenes, Dockerfiles, compose, `k8s/` o workflows.
- Si un revisor da `NO APTO`, se vuelve a delegar al desarrollador y se repite (maximo 3 vueltas; despues, issue con la label `bloqueada`).
- `.claude/**` y `.githooks/**` estan en `permissions.deny` de edicion: los agentes no cambian hooks, skills ni agentes; esos cambios los hace el usuario.
- Un worktree, una issue, un PR. Nada se queda sin commit en un worktree sin issue asociada.
