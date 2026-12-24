# AGENTS.md

Este fichero solo apunta a las reglas. La unica fuente de reglas del proyecto es `CLAUDE.md`: leelo entero antes de hacer nada y obedecelo.

Prohibiciones clave (el detalle esta en `CLAUDE.md`):

- Sin `git commit`, `git push` ni crear PR fuera de `/issue-work`.
- Nada de push, issues ni PR en el upstream Anyesh/wardrowbe: todo en hugovelez16/wardrowbe.
- No leer `.env` ni tokens, ni copiarlos a ningun sitio.
- Editar ficheros solo con las herramientas de edicion del agente. Nada de `sed -i`, `echo >` ni heredocs sobre ficheros del repo.
- Sin emojis en codigo, comentarios, commits ni respuestas.
- No editar `CHANGELOG.md`: lo genera release-please.
- No ampliar el alcance: haz solo lo que pide el encargo y devuelve un resultado breve y verificable.
- No tocar `.claude/**` ni `.githooks/**`.
