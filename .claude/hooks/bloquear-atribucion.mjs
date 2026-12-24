#!/usr/bin/env node
// Hook PreToolUse (Bash): bloquea gh issue/pr create|edit|comment y gh api de
// issues y PR cuando el titulo o el cuerpo llevan atribucion a Claude/IA.
// Fail-closed: ante un error, bloquea.
import { readFileSync, statSync } from 'node:fs';
import { evaluarAtribucion } from './lib/bloquear-atribucion.mjs';

const MAX_BYTES = 1024 * 1024;

// Solo ficheros regulares de hasta 1 MiB: un FIFO o un dispositivo colgaria el hook.
function leerFichero(ruta) {
  const st = statSync(ruta);
  if (!st.isFile()) throw new Error('no es un fichero regular');
  if (st.size > MAX_BYTES) throw new Error('fichero mayor de 1 MiB');
  return readFileSync(ruta, 'utf8');
}

let entrada = '';
for await (const trozo of process.stdin) entrada += trozo;

let datos;
try {
  datos = JSON.parse(entrada);
} catch {
  process.stderr.write('[ERROR] bloquear-atribucion: entrada del hook no es JSON valido; se bloquea por seguridad.\n');
  process.exit(2);
}

const comando = datos?.tool_input?.command;
if (typeof comando !== 'string') process.exit(0);

let resultado;
try {
  resultado = evaluarAtribucion(
    comando,
    leerFichero,
    typeof datos.cwd === 'string' ? datos.cwd : undefined,
  );
} catch (e) {
  resultado = { bloquear: true, motivo: `no se pudo evaluar el comando (${e.message.split('\n')[0]})` };
}

if (resultado.bloquear) {
  process.stderr.write(`[ERROR] Comando bloqueado por bloquear-atribucion: ${resultado.motivo}. Ver CLAUDE.md reglas 4 y 5.\n`);
  process.exit(2);
}
