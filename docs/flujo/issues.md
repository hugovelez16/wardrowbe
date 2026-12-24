# Issues

Toda tarea vive como issue en GitHub, en el fork hugovelez16/wardrowbe (nunca en el upstream Anyesh/wardrowbe), y el backlog es la lista de issues abiertas: no hay copia en ficheros del repositorio. Todo comando `gh` lleva `--repo hugovelez16/wardrowbe`.

Este repo no tiene un GitHub Project con Status nativo, asi que el estado se lleva con labels `estado/*`. Si en el futuro se crea un Project o se activa el Status nativo de las issues, este fichero y las skills se actualizan en una issue propia; hasta entonces no se usan mutaciones GraphQL.

## Estados

| Estado | Label | Como se reconoce | Quien lo cambia |
|---|---|---|---|
| Backlog | `estado/backlog` | Issue abierta nueva | `issue-create` |
| Listo para agente | `estado/todo` | Label `estado/todo` | El usuario, con `issue-triage` |
| En curso | `estado/in-progress` | Label `estado/in-progress` | `issue-work` al empezar |
| En revision | `estado/in-review` | Label `estado/in-review` (hay un PR abierto con `Closes #<n>`) | `issue-work` al abrir el PR |
| Hecha | (sin label de estado) | Issue cerrada por el merge del PR; `Closes #<n>` la cierra sola | El merge del PR |
| Bloqueada | la que tuviera, normalmente `estado/backlog`, mas `bloqueada` | Label `bloqueada`; el motivo esta en un comentario | `issue-work` o el usuario |

Una issue abierta tiene exactamente una label `estado/*` (mas, a veces, `bloqueada`). Al cerrarse se le quitan las `estado/*`.

## Cambiar de estado

Una sola orden quita la label anterior y pone la nueva:

```bash
gh issue edit <n> --repo hugovelez16/wardrowbe \
  --remove-label "estado/<actual>" --add-label "estado/<nuevo>"
```

Leer el estado de una issue:

```bash
gh issue view <n> --repo hugovelez16/wardrowbe --json state,labels \
  --jq '{state, estados: [.labels[].name | select(startswith("estado/"))]}'
```

Reglas:

1. Tras cada cambio, lee el estado para confirmarlo. Si no coincide, reintenta una vez y, si sigue mal, deja un `[WARNING]` en el informe.
2. Nunca se da por hecha una transicion antes de confirmarla con la lectura.
3. Una issue sin ninguna label `estado/*` se trata como `Backlog` y se le pone `estado/backlog`.

## Lanzar el agente en el workspace de Orca

Cada workspace de Orca tiene una sola pestana con el agente: se reutiliza el primer terminal que Orca abre al crear el worktree, no se abre una pestana nueva. El worktree y el workspace se llaman `<n>-<descripcion>`, igual que la cola de la rama.

Worktree nuevo, todo en un paso:

```bash
orca worktree create --name <n>-<descripcion> --branch <tipo>/<n>-<descripcion> \
  --base-branch origin/main --no-parent --issue <n> --setup skip \
  --agent claude --prompt '/issue-work <n>' --surface terminal --json
```

Worktree ya creado con un shell libre en su primer terminal: se escribe el comando en ese terminal. No se usa `orca agent launch`, que abre una pestana nueva.

```bash
orca terminal list --worktree path:<ruta> --json   # obtiene el handle del terminal
orca terminal send --terminal <handle> --text 'claude "/issue-work <n>"' --enter
```

Comprobaciones:

1. `ok: true` del lanzamiento no prueba que el agente arranque: solo dice que Orca acepto la orden. Se comprueba leyendo el terminal (`orca terminal read --terminal <handle>`) o, pasado un rato, que la issue tiene `estado/in-progress`.
2. `orca terminal list --worktree path:<ruta> --json` debe devolver un solo terminal (`totalCount: 1`) con `agentIdentity` `claude`. Si hay dos, el agente se lanzo en una pestana nueva.

Cierre, tras el merge y como ultima accion del agente:

```bash
orca worktree rm --worktree path:<ruta> --delete-branch --json
```

Los terminales ya abiertos no se cierran y la eleccion Chat o CLI de Orca del usuario no se cambia: `--surface terminal` solo fija la superficie de ese lanzamiento.

## Una issue esta lista cuando

1. Tiene un solo objetivo y produce un PR.
2. Cita rutas exactas en "Contexto a leer" (nunca "docs/").
3. Tiene criterios de aceptacion verificables con un comando o un test (los comandos de `CLAUDE.md`, seccion Comandos).
4. Declara lo que queda fuera de alcance y los ficheros probables, incluida la migracion Alembic si la hay.

## Labels

- `tipo/feat`, `tipo/fix`, `tipo/docs`, `tipo/refactor`, `tipo/test`, `tipo/chore`, `tipo/ci`, `tipo/build`, `tipo/perf` (el tipo coincide con el del Conventional Commit)
- `area/backend`, `area/frontend`, `area/infra`, `area/docs`
- `prioridad/alta`, `prioridad/media`, `prioridad/baja`
- `estado/backlog`, `estado/todo`, `estado/in-progress`, `estado/in-review`, `bloqueada`
- `migracion`, `modelo/opus`

Las labels que no existan en el fork se crean una vez con `gh label create <nombre> --repo hugovelez16/wardrowbe`. El workflow `pr-triage` y `.github/labeler.yml` ponen sus propias labels (`python`, `javascript`, `docker`, `github_actions`) en los PR; no se mezclan con estas.

## Plantillas

Las issues de bug e idea pueden abrirse con las plantillas web de `.github/ISSUE_TEMPLATE/` (`bug_report.yml`, `feature_request.yml`). Las issues que crean las skills usan estos cuerpos, con secciones fijas:

- Tarea para un agente: `### Objetivo`, `### Contexto a leer`, `### Reglas afectadas`, `### Criterios de aceptacion`, `### Fuera de alcance`, `### Ficheros probables`.
- Bug: `### Pasos`, `### Esperado`, `### Obtenido`, `### Entorno`.
- Idea: `### Problema`, `### Propuesta`, `### Prioridad sugerida`.

## Sincronizar con el upstream

Si existe un remoto `upstream`, solo se hace `git fetch upstream`, y dentro de una issue propia (`chore/<n>-sincroniza-upstream`) que fusiona los cambios en una rama del fork y pasa por PR a `main` del fork. Nunca se hace push, issue ni PR contra el upstream.

## Limites

Maximo 2 issues en curso (`estado/in-progress` mas `estado/in-review`), sin compartir ficheros y con una sola migracion Alembic a la vez.
