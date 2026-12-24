---
name: issue-work
description: Lleva una issue de wardrowbe de principio a fin dentro de su worktree - lee la issue y el contexto que cita, implementa con TDD delegando en subagentes, verifica, pasa code-reviewer (y security-reviewer si aplica), hace commit, push y PR a main con Closes #n, y hace merge commit solo si los checks estan en verde y el veredicto es APTO. Usar con "/issue-work <n>" dentro del worktree de la issue.
---

# issue-work

La issue es la especificacion. No necesitas la conversacion que la origino. Eres el orquestador: delegas la implementacion y las pruebas en subagentes y decides tu. Todo `gh` lleva `--repo hugovelez16/wardrowbe` y todo va al fork, nunca al upstream Anyesh/wardrowbe.

## Delegacion (obligatoria)

Delega la implementacion y las pruebas, y tambien lo mecanico: git, `gh`, esperar checks, merge y ediciones acotadas van a un subagente haiku (`general-purpose` con `model: haiku`, o `developer` y `tester`); la revision va a `code-reviewer` y, si aplica, a `security-reviewer` (sonnet). Tu decides, preguntas y verificas con un comando corto. Prohibidos los forks.

## Autorizacion

Ejecutar esta skill sobre una issue con `estado/todo` autoriza, solo para esa issue y su rama: commits, `git push -u origin <rama>`, abrir un PR a `main`, sincronizarla con `git merge origin/main` y hacer merge commit a `main` si se cumplen las condiciones del paso 6.5. Tras el merge, cerrar esa misma issue si sigue abierta.

No autoriza: push a `main`, force-push, squash o rebase, push o PR al remoto `upstream`, tocar otras ramas o issues, leer `.env`, cambiar secretos del repositorio ni salirse del alcance de la issue. Los hooks bloquean lo peor, pero la responsabilidad es tuya.

## Checkpoints, reanudacion y pausa

- **Checkpoint.** Al terminar cada fase (plan, tests en rojo, implementacion en verde, verificacion), commit local `wip(<ambito>): <fase>`. Sin cambios (por ejemplo, el plan), usa `git commit --allow-empty` con el plan en el cuerpo. Los `wip` no se suben: el paso 6.1 los compone en commits atomicos antes del primer push.
- **Pausa.** Si recibes "pausa": checkpoint (con `git add` solo de ficheros de la issue), comenta en la issue la fase y el siguiente paso, y para.
- **Reanudar.** Al arrancar, antes del paso 1, detecta el estado y continua desde ahi:

  ```bash
  git status -s
  git log --oneline origin/main..HEAD
  git ls-remote --heads origin <rama>
  gh pr list --repo hugovelez16/wardrowbe --head <rama> --state all --json number,state,mergedAt
  gh issue view <n> --repo hugovelez16/wardrowbe --comments
  ```

  | Estado | Continua en |
  |---|---|
  | Cambios sin commit | Fase de esos cambios; haz su checkpoint |
  | Ultimo `wip` de plan | Paso 3 |
  | Ultimo `wip` de tests en rojo | Paso 3, implementacion |
  | Ultimo `wip` de implementacion | Paso 4 |
  | Ultimo `wip` de verificacion | Paso 5 |
  | Sin `wip`, rama en el remoto | Paso 6.3 (hay PR?) |
  | PR abierta | Paso 6.4 en adelante |
  | PR fusionada | Paso 6.6 (cierre) y 6.7 (limpieza), con el informe del paso 7 |

  Si no encaja con ninguna fila, para y comenta en la issue.
- **Efectos externos idempotentes.** Antes de crear un PR o un comentario, comprueba si ya existe. Firma tus comentarios con `[issue-work #<n>] <fase>`.

## Flujo

### 1. Contexto (solo lectura)

1. `gh issue view <n> --repo hugovelez16/wardrowbe --comments`.
2. Lee `CLAUDE.md` y SOLO las rutas de "Contexto a leer" y "Ficheros probables". No explores el repo entero.
3. Comprueba que `git branch --show-current` es `<tipo>/<n>-...`. Si no, para.
4. Si falta contexto o hay una regla ambigua: comenta la duda en la issue, devuelvela a `estado/backlog` y para.
5. Si "Ficheros probables" incluye `.claude/**` o `.githooks/**`, para sin tocar nada: estan en `permissions.deny` y las cambia el usuario. Comentalo en la issue, anade la label `bloqueada` (`gh issue edit <n> --repo hugovelez16/wardrowbe --add-label bloqueada`) y devuelvela a `estado/backlog`.
6. Marca la issue como en curso (si no lo esta): `estado/in-progress`. Ese es su estado hasta que haya PR.

Los cambios de estado usan `gh issue edit <n> --repo hugovelez16/wardrowbe --remove-label "estado/<actual>" --add-label "estado/<nuevo>"` (`docs/flujo/issues.md`). Tras cada cambio, lee el estado para confirmarlo. Si falla, avisa con `[WARNING]`, reintenta una vez y, si sigue sin fijarse, deja el aviso en el informe y sigue con el estado como estaba. No dejes la issue sin label de estado ni des por hecha una transicion antes de confirmarla.

### 2. Plan

Plan corto: que ficheros, que tests y en que orden, cubriendo cada criterio de aceptacion. Indica si hay migracion Alembic. No lo pidas aprobar: la issue ya es el encargo. Checkpoint: `wip(<ambito>): plan`.

### 3. Implementacion

- Delega con el contexto exacto (rutas, firmas, texto de las reglas citadas, criterio de aceptacion y comando de verificacion). Nunca "lee docs/":
  - `tester` (haiku): escribe primero los tests y los ve fallar. Checkpoint `wip(<ambito>): tests en rojo`.
  - `developer` (haiku): implementa. En paralelo solo si no tocan los mismos ficheros (por ejemplo, backend y frontend por separado). Si se atasca dos veces, relanzalo con `model: sonnet`.
- Cuando todo este en verde: checkpoint `wip(<ambito>): implementacion`.
- Solo docs: escribe el contenido tu y haz el checkpoint.
- Lo que encuentres fuera del alcance no lo arregles: registralo con `/issue-create` y citalo en el PR.

### 4. Verificacion

Los comandos de `.github/workflows/ci.yml`, solo los que el cambio afecta mas lo que pida la issue. Backend, desde `backend/`:

```bash
pip install -r requirements.txt && pip install ruff
ruff check .
ruff format --check .
pytest -v --tb=short
cd .. && python backend/scripts/check_migration_heads.py   # si hay migracion o cambia el modelo
```

Frontend, desde `frontend/`:

```bash
npm ci
npm run lint
npx tsc --noEmit
npm run i18n:check
npm run vocab:check
npm test -- --run
npm run build
```

- Los tests de backend necesitan PostgreSQL y Redis (`TEST_DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `STORAGE_PATH`, con valores de prueba, ver `ci.yml`). Si no puedes levantarlos, dilo en el informe en lugar de afirmar que pasan.
- Si tocas Dockerfiles, compose o `k8s/`, el CI ademas construye las imagenes (`docker-build`); verifica con `docker compose config` y deja la construccion al CI.
- Comprueba cada criterio con su comando y guarda la salida resumida. Checkpoint: `wip(<ambito>): verificacion`.
- Como maximo 3 vueltas de correccion. Si tras 3 sigue fallando, no hagas push: comenta en la issue que falla, anade la label `bloqueada`, devuelvela a `estado/backlog` y para.

### 5. Revision

Lanza `code-reviewer` con el numero de la issue, la salida de `git diff origin/main...HEAD` y el texto de las reglas citadas. Ademas `security-reviewer` si el diff toca autenticacion, secretos, endpoints expuestos, subida de ficheros o imagenes, Dockerfiles, compose, `k8s/` o workflows. El veredicto final es `APTO` solo si todos los revisores lanzados dan `APTO`. Con `NO APTO`, corrige y vuelve al paso 4; cada correccion cuenta como vuelta.

### 6. Entrega

1. **Commits.** No se toca `CHANGELOG.md`: lo genera release-please a partir de los commits. Commits atomicos, Conventional Commits en espanol (`<tipo>(<ambito>): <resumen en imperativo y minuscula, sin punto final>`, tipo en ingles), sin emojis y sin `Co-Authored-By` ni pies de atribucion. Revisa `git status -s` y no metas ficheros ajenos a la issue. Compon los `wip` (con merge commit llegarian tal cual a `main`):

   ```bash
   git reset --soft "$(git merge-base origin/main HEAD)"
   # despues, commits atomicos con git add de los ficheros de cada uno
   ```

   Es seguro solo si la rama no esta en el remoto.
2. **Push.** Comprueba que `git log origin/main..HEAD --format=%s` no contiene `wip(`. Despues `git push -u origin <rama>` (siempre `origin`, que es el fork).
3. **PR.** Si ya existe (`gh pr list --repo hugovelez16/wardrowbe --head <rama> --state open`), reutilizalo. Si no, escribe el cuerpo en el scratchpad con las secciones de `.github/PULL_REQUEST_TEMPLATE.md`, `Closes #<n>` y la verificacion real:

   ```bash
   gh pr create --repo hugovelez16/wardrowbe --base main \
     --title "<tipo>(<ambito>): <descripcion>" --body-file <fichero>
   ```

   El titulo debe pasar `semantic-pr-title` (tipos feat, fix, docs, refactor, test, chore, ci, build, perf, style, revert). Con el PR abierto, pasa la issue a `estado/in-review`.

4. **Checks.** `gh pr checks <pr> --repo hugovelez16/wardrowbe --watch`. Si alguno falla, diagnostica con `gh run view <id> --repo hugovelez16/wardrowbe --log-failed`, corrige, commit normal, push y vuelve a mirar. Cuenta como vuelta.
5. **Sincronizacion y merge.** Mira `gh pr view <pr> --repo hugovelez16/wardrowbe --json mergeable,mergeStateStatus`. Si es `DIRTY` o `BEHIND`: `git fetch origin && git merge origin/main`, nunca rebase ni force-push. Conflictos: en `backend/migrations/`, si `main` trae otra migracion, no edites la suya, regenera la tuya encima y comprueba con `python backend/scripts/check_migration_heads.py` que queda un solo head; en `frontend/lib/generated`, regenera con `npm run vocab:gen`; en cualquier otro fichero, para y comenta en el PR. Repite la verificacion del paso 4, commit del merge, push normal y espera los checks. Solo con checks en verde y veredicto `APTO`:

   ```bash
   gh pr merge <pr> --repo hugovelez16/wardrowbe --merge --delete-branch
   gh pr view <pr> --repo hugovelez16/wardrowbe --json state,mergedAt
   ```

   Desde un worktree, `--delete-branch` puede terminar con error porque no puede hacer checkout de `main` (lo ocupa el checkout principal) aunque el merge remoto se haya hecho. No te fies del codigo de salida: si `state` es `MERGED`, sigue con el paso 6.6; si no, comenta el error en el PR y para. Si no se cumplen las dos condiciones, comenta en el PR que falta y para. Si el PR toca `.github/workflows/`, `release-please-config.json`, `.release-please-manifest.json`, Dockerfiles, `docker-compose*`, `k8s/` o secretos, no hagas merge: deja la decision al usuario.
6. **Cierre.** Solo con `state` `MERGED` confirmado. Comprueba y cierra la issue si sigue abierta (`gh issue close <n> --repo hugovelez16/wardrowbe --comment "Hecho en #<pr>."`) y quitale la label `estado/in-review`. Publica el informe del paso 7 como comentario firmado `[issue-work #<n>] informe`.
7. **Limpieza.** Solo con `state` `MERGED` confirmado y como ULTIMA accion, tras el informe: archiva tu propio workspace de Orca y borra la rama local. Orca detiene al agente que lo ejecuta, asi que no hay nada despues.

   ```bash
   orca worktree rm --worktree "path:$(git rev-parse --show-toplevel)" --delete-branch --json
   ```

   No uses `--force`. Si el PR no esta `MERGED`, no limpies. Solo tu worktree: nunca otro ni el checkout principal. Si la rama local no se borra (Orca no prueba que este fusionada), no insistas: lo reporta el orquestador.

### 7. Informe

Devuelve la URL de la issue y la del PR, si se hizo merge o no y por que, la verificacion (comando y resultado, y lo que no se pudo ejecutar), las issues creadas durante el trabajo y el veredicto de cada revisor.
