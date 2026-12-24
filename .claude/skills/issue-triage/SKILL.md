---
name: issue-triage
description: Revisa el backlog de wardrowbe (hugovelez16/wardrowbe), completa las issues incompletas y propone pasarlas a estado `estado/todo` (Listo para agente). Usar cuando el usuario pregunte que hay pendiente, pida revisar el backlog, hacer triaje o elegir la siguiente issue.
---

# issue-triage

Mantiene el backlog util: las issues en `estado/todo` tienen que estar listas de verdad. La referencia es `docs/flujo/issues.md`, cuya seccion "Cambiar de estado" define como leer y escribir el estado con labels; las reglas, `CLAUDE.md`. Trabaja solo sobre hugovelez16/wardrowbe, nunca el upstream.

## Reglas

- Propones; el usuario decide. Solo cambias el estado (`estado/todo`/`estado/backlog`) o cierras issues con su confirmacion, o si lo ha pedido en ese mismo mensaje.
- Si cierras una issue (duplicada, obsoleta o descartada), deja siempre un comentario con el motivo.
- No cambies el alcance de una issue sin preguntar.

## Flujo

### 1. Resumen

```bash
gh issue list --repo hugovelez16/wardrowbe --state open --limit 200 \
  --json number,title,updatedAt,labels
gh pr list --repo hugovelez16/wardrowbe --state open \
  --json number,headRefName
git worktree list
```

El estado sale de la label `estado/*` (`docs/flujo/issues.md`): `estado/todo` = "Listo para agente"; `estado/in-progress` = "En curso"; `estado/in-review` = "En revision"; `estado/backlog` o sin label de estado = Backlog; la label `bloqueada` marca "Bloqueada" y manda sobre el estado. Presenta una tabla por estado y, dentro de cada uno, por prioridad:

| # | Titulo | Estado | Prioridad | Areas | Migracion |

Senala issues sin `tipo/*` o sin `prioridad/*`, issues con mas de una label `estado/*`, issues en `estado/in-progress` sin actividad en 7 dias o sin worktree, worktrees sin issue asociada, issues en `estado/in-review` cuyo PR ya esta cerrado o fusionado y posibles duplicados.

### 2. Triaje

Para cada issue en Backlog que el usuario quiera preparar:

1. Comprueba los 4 criterios de "listo" de `docs/flujo/issues.md`.
2. Si falta informacion que puedes sacar del repo (rutas, comandos de verificacion), completala con `gh issue edit <n> --repo hugovelez16/wardrowbe --body-file <fichero>`. Respeta las secciones del cuerpo.
3. Si falta una decision del usuario, comenta en la issue con `gh issue comment <n> --repo hugovelez16/wardrowbe` y apuntalo en la tabla final.
4. Con el OK del usuario, ponla lista: `gh issue edit <n> --repo hugovelez16/wardrowbe --remove-label estado/backlog --add-label estado/todo`. Si una issue en `estado/todo` deja de cumplir el criterio, devuelvela a `estado/backlog` igual. Tras escribir, lee el estado para confirmarlo; si falla, avisa con `[WARNING]`.

### 3. Siguiente trabajo

Propon issues en `estado/todo`, ordenadas por prioridad, e indica cuales se pueden lanzar en paralelo: no comparten ficheros y como mucho una lleva migracion Alembic (maximo 2 en curso). El usuario o el orquestador crea el worktree y lanza `claude "/issue-work <n>"` en cada una.
