---
name: issue-create
description: Registra una issue en GitHub (hugovelez16/wardrowbe) con el cuerpo que toque (tarea-agente, bug o idea), despues de buscar duplicados, con labels tipo/area/prioridad, en Backlog (label estado/backlog). Usar cuando el usuario pida crear una issue, apuntar algo o dejar una tarea pendiente, o cuando un agente encuentre algo fuera del alcance de su issue.
---

# issue-create

Convierte una peticion o un hallazgo en una issue que otro agente, sin acceso a esta conversacion, pueda trabajar. La referencia de cuerpos, labels y estados es `docs/flujo/issues.md`; las reglas, `CLAUDE.md`. Las issues van siempre al fork hugovelez16/wardrowbe, nunca al upstream.

## Reglas

- Todo en espanol y sin emojis (CLAUDE.md regla 7).
- No inventes. Cada ruta y cada regla citada se ha comprobado. Lo que no se sabe va en el cuerpo como "Pregunta abierta", y la issue se queda en Backlog.
- Una issue tiene un objetivo y produce un PR. Si no cabe, dividela. Si incluye una migracion Alembic, lleva la label `migracion`.
- Nunca pegues secretos, contenido de `.env` ni datos personales en el cuerpo.
- **Confirmacion:**
  - En una sesion interactiva, muestra el borrador (titulo, labels y cuerpo) y espera el OK.
  - Si te invoca un agente desde `issue-work`, por un hallazgo fuera de su alcance, creala directamente en Backlog.

## Flujo

### 1. Duplicados

```bash
gh issue list --repo hugovelez16/wardrowbe --state all --search "<palabras clave>" --json number,title,state
```

- Si existe una equivalente abierta, anade la informacion con `gh issue comment <n> --repo hugovelez16/wardrowbe --body-file <fichero>` y devuelve su numero.
- Si existe cerrada, citala en el cuerpo.

### 2. Cuerpo

| Caso | Cuerpo |
|---|---|
| Trabajo concreto que puede hacer un agente | `### Objetivo`, `### Contexto a leer`, `### Reglas afectadas`, `### Criterios de aceptacion`, `### Fuera de alcance`, `### Ficheros probables` |
| Algo roto | `### Pasos`, `### Esperado`, `### Obtenido`, `### Entorno` |
| Idea sin refinar o futura | `### Problema`, `### Propuesta`, `### Prioridad sugerida` |

En "Contexto a leer" van rutas exactas con seccion, por ejemplo `backend/app/services/<fichero>.py` o `CONTRIBUTING.md`, nunca "docs/". En "Criterios de aceptacion", comandos de `CLAUDE.md` (seccion Comandos) que los verifiquen.

### 3. Titulo y labels

- Titulo: `<tipo>(<ambito>): <descripcion en espanol>`, con el tipo en ingles valido para `semantic-pr-title` (feat, fix, docs, refactor, test, chore, ci, build, perf, style, revert).
- Labels: un `tipo/*`, al menos un `area/*`, un `prioridad/*` y `estado/backlog`. `modelo/opus` solo si exige criterio (arquitectura, seguridad, diseno de la recomendacion por IA). `migracion` si hay migracion Alembic.

### 4. Registro

Escribe el cuerpo en un fichero del scratchpad y crea la issue:

```bash
gh issue create --repo hugovelez16/wardrowbe \
  --title "<titulo>" --body-file <fichero> \
  --label "tipo/<x>" --label "area/<y>" --label "prioridad/<z>" --label "estado/backlog"
```

Si una label no existe, `gh` falla: crea la label (`gh label create <nombre> --repo hugovelez16/wardrowbe`) y repite. Comprueba el estado tras crearla (`docs/flujo/issues.md`, seccion "Cambiar de estado"); si falta `estado/backlog`, ponla. Si falla, avisa con `[WARNING]` y sigue.

### 5. Informe

Devuelve el numero, el titulo y la URL. Si le falta algo para estar "Listo para agente" (`docs/flujo/issues.md`), enumeralo.
