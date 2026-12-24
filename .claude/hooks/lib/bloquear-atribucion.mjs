// Logica pura del hook bloquear-atribucion (CLAUDE.md reglas 4 y 5).
// Bloquea los comandos `gh` que crean o editan issues, PR y comentarios con
// atribucion a Claude/IA en el titulo o el cuerpo. La lectura de ficheros se
// inyecta para poder probar sin disco:
//   leerFichero(ruta)  texto del fichero (ruta ya unida al directorio) o lanza
// Es una red de seguridad, no una barrera completa (docs/flujo/git.md).
import { homedir } from 'node:os';
import { join, normalize } from 'node:path';
import { SHELLS, analizarShell, nombreComando, quitarPrefijos, segmentar, unirDir } from './bash.mjs';

export { segmentar };

const EXPANSION = /[$`]/;
const QUITA = 'quita la linea de atribucion a Claude/IA';
const GH_ESCRITURA = { issue: new Set(['create', 'edit', 'comment']), pr: new Set(['create', 'edit', 'comment']) };
const GH_API_OPCIONES_CON_VALOR = new Set([
  '-X', '--method', '-f', '--raw-field', '-F', '--field', '-H', '--header', '--input', '-q', '--jq', '-t', '--template',
  '--hostname', '--cache', '-p', '--preview',
]);
const RUTA_API_ESCRITURA = /\/(issues|pulls)(\/|$|\?)/;
const VERBOS_PIE = '(?:generated|created|made|built|written|authored|powered|assisted)';
const PIE_CLAUDE_CODE = new RegExp(`^(?:${VERBOS_PIE}\\s+(?:by|with|using|via)\\s+)?claude\\s+code$`, 'i');

// true si el texto lleva una linea de atribucion a Claude/IA.
export function contieneAtribucion(texto) {
  if (/generated\s+(by|with)\s+\[?claude/i.test(texto)) return true;
  for (const linea of texto.split(/\r?\n/)) {
    if (/co-authored-by\s*:/i.test(linea) && /claude|anthropic/i.test(linea)) return true;
    const limpia = linea
      .replace(/\(\s*https?:\/\/[^)]{0,500}\)/gi, ' ')
      .replace(/[[\]*_>#`~-]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    if (PIE_CLAUDE_CODE.test(limpia)) return true;
  }
  return false;
}

const expandirHome = (ruta) => (ruta === '~' || ruta.startsWith('~/') ? join(homedir(), ruta.slice(1)) : ruta);

// Lee un fichero que aporta texto al cuerpo. `-` significa stdin (heredocs).
// Devuelve el motivo de bloqueo o null.
function revisarFichero(rutaCruda, nombre, ctx) {
  let ruta = rutaCruda;
  if (ruta !== '-' && !EXPANSION.test(ruta)) {
    const completa = normalize(unirDir(ctx.dir, expandirHome(ruta)));
    if (completa === '/dev/stdin' || completa === '/dev/fd/0') {
      ruta = '-';
    } else if (/^\/(dev|proc)(\/|$)/.test(completa) || /^\/(dev|proc)(\/|$)/.test(normalize(ruta))) {
      return `${nombre} en ruta del sistema (/dev o /proc): no se puede revisar`;
    }
  }
  if (ruta === '-') {
    if (ctx.heredocs.length === 0) return `${nombre} leido de stdin sin heredoc: no se puede revisar`;
    return contieneAtribucion(ctx.heredocs.join('\n')) ? `atribucion a Claude/IA en el ${nombre}; ${QUITA}` : null;
  }
  if (EXPANSION.test(ruta)) return `ruta del ${nombre} con expansion de shell: no se puede revisar`;
  let texto;
  try {
    texto = ctx.leerFichero(unirDir(ctx.dir, expandirHome(ruta)));
  } catch {
    return `${nombre} ilegible: no se puede revisar`;
  }
  return contieneAtribucion(String(texto)) ? `atribucion a Claude/IA en el ${nombre}; ${QUITA}` : null;
}

// Lee la opcion en args[i]. Devuelve { valor, consumidos } o null.
function leerOpcion(args, i, cortas, largas) {
  const a = args[i];
  for (const l of largas) {
    if (a === l) return { valor: args[i + 1] ?? '', consumidos: 2 };
    if (a.startsWith(`${l}=`)) return { valor: a.slice(l.length + 1), consumidos: 1 };
  }
  for (const c of cortas) {
    if (a === c) return { valor: args[i + 1] ?? '', consumidos: 2 };
    if (a.startsWith(c) && a.length > 2 && a[1] !== '-') return { valor: a.slice(2), consumidos: 1 };
  }
  return null;
}

function evaluarGhEscritura(args, ctx) {
  for (let i = 0; i < args.length; i++) {
    let o = leerOpcion(args, i, ['-t'], ['--title']);
    if (o) {
      if (contieneAtribucion(o.valor)) return `atribucion a Claude/IA en el titulo; ${QUITA}`;
      i += o.consumidos - 1;
      continue;
    }
    o = leerOpcion(args, i, ['-b'], ['--body']);
    if (o) {
      if (contieneAtribucion(o.valor)) return `atribucion a Claude/IA en el cuerpo; ${QUITA}`;
      i += o.consumidos - 1;
      continue;
    }
    o = leerOpcion(args, i, ['-F'], ['--body-file']);
    if (o) {
      const motivo = revisarFichero(o.valor, 'fichero de cuerpo', ctx);
      if (motivo) return motivo;
      i += o.consumidos - 1;
    }
  }
  return null;
}

function evaluarGhApi(args, ctx) {
  let metodo = null;
  let ruta = null;
  let conCampos = false;
  const campos = [];
  const entradas = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    const largo = /^(--[a-z-]+)=(.*)$/s.exec(a);
    const opcion = largo ? largo[1] : a;
    const valorEnLinea = largo ? largo[2] : /^-X(.+)$/s.exec(a)?.[1];
    if (opcion === '-X' || opcion === '--method' || /^-X./.test(a)) {
      metodo = (valorEnLinea ?? args[++i] ?? '').toUpperCase();
    } else if (['-f', '--raw-field', '-F', '--field'].includes(opcion)) {
      conCampos = true;
      const valor = valorEnLinea ?? args[++i] ?? '';
      const eq = valor.indexOf('=');
      if (eq < 0) continue;
      campos.push({ nombre: valor.slice(0, eq), valor: valor.slice(eq + 1), tipado: opcion === '-F' || opcion === '--field' });
    } else if (opcion === '--input') {
      conCampos = true;
      entradas.push(valorEnLinea ?? args[++i] ?? '');
    } else if (GH_API_OPCIONES_CON_VALOR.has(opcion)) {
      if (valorEnLinea === undefined) i++;
    } else if (!a.startsWith('-') && ruta === null) {
      ruta = a;
    }
  }
  if (ruta === null || !RUTA_API_ESCRITURA.test(`/${ruta}`)) return null;
  const efectivo = metodo ?? (conCampos ? 'POST' : 'GET');
  if (efectivo === 'GET' || efectivo === 'HEAD') return null;
  for (const c of campos) {
    if (c.nombre !== 'title' && c.nombre !== 'body') continue;
    if (c.tipado && c.valor.startsWith('@')) {
      const motivo = revisarFichero(c.valor.slice(1), 'fichero de campo de gh api', ctx);
      if (motivo) return motivo;
    } else if (contieneAtribucion(c.valor)) {
      return `atribucion a Claude/IA en el campo ${c.nombre} de gh api; ${QUITA}`;
    }
  }
  for (const ruta_ of entradas) {
    const motivo = revisarFichero(ruta_, 'fichero de entrada de gh api', ctx);
    if (motivo) return motivo;
  }
  return null;
}

function evaluarGh(args, ctx) {
  const resto = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '-R' || args[i] === '--repo') i++;
    else if (args[i].startsWith('--repo=')) continue;
    else resto.push(args[i]);
  }
  if (resto[0] === 'api') return evaluarGhApi(resto.slice(1), ctx);
  if (GH_ESCRITURA[resto[0]]?.has(resto[1])) return evaluarGhEscritura(resto.slice(2), ctx);
  return null;
}

// Cadenas que un prefijo ejecuta como comando: `env -S "<cmd>"` y
// `flock <fichero> -c "<cmd>"`. Se vuelven a evaluar como un comando entero.
function comandosEmbebidos(crudo) {
  const salida = [];
  const indice = (nombre) => crudo.findIndex((t, i) => !crudo.citado?.[i] && nombreComando(t) === nombre);
  const e = indice('env');
  if (e >= 0) {
    for (let j = e + 1; j < crudo.length; j++) {
      const t = crudo[j];
      if (/^-[A-Za-z]*S$/.test(t) || t === '--split-string') {
        salida.push(crudo.slice(j + 1).join(' '));
        break;
      }
      const corto = /^-[A-Za-z]*S(.+)$/s.exec(t) ?? /^--split-string=(.*)$/s.exec(t);
      if (corto) {
        salida.push([corto[1], ...crudo.slice(j + 1)].join(' '));
        break;
      }
    }
  }
  const f = indice('flock');
  if (f >= 0) {
    for (let j = f + 1; j < crudo.length; j++) {
      const t = crudo[j];
      if (t === '-c' || t === '--command') {
        salida.push(crudo[j + 1] ?? '');
        break;
      }
      const largo = /^--command=(.*)$/s.exec(t);
      if (largo) {
        salida.push(largo[1]);
        break;
      }
    }
  }
  return salida;
}

export function evaluarAtribucion(comando, leerFichero, dirInicial, profundidad = 0) {
  if (profundidad > 5) return { bloquear: true, motivo: 'anidamiento de shells demasiado profundo' };
  let dir = dirInicial;
  for (const crudo of segmentar(comando)) {
    for (const cadena of comandosEmbebidos(crudo)) {
      const r = evaluarAtribucion(cadena, leerFichero, dir, profundidad + 1);
      if (r.bloquear) return r;
    }
    const tokens = quitarPrefijos(crudo);
    if (tokens.length === 0) continue;
    const cmd = nombreComando(tokens[0]);
    const args = tokens.slice(1);
    let motivo = null;
    if (cmd === 'cd') {
      dir = unirDir(dir, args[0] ?? '');
    } else if (SHELLS.has(cmd)) {
      const shell = analizarShell(args);
      if (shell.tipo === 'c' || shell.tipo === 'herestring') {
        const r = evaluarAtribucion(shell.codigo, leerFichero, dir, profundidad + 1);
        if (r.bloquear) return r;
      } else if (shell.tipo === 'stdin') {
        for (const cuerpo of tokens.heredocs) {
          const r = evaluarAtribucion(cuerpo, leerFichero, dir, profundidad + 1);
          if (r.bloquear) return r;
        }
      }
    } else if (cmd === 'eval') {
      const r = evaluarAtribucion(args.join(' '), leerFichero, dir, profundidad + 1);
      if (r.bloquear) return r;
    } else if (cmd === 'gh') {
      motivo = evaluarGh(args, { leerFichero, dir, heredocs: tokens.heredocs ?? [] });
    }
    if (motivo) return { bloquear: true, motivo };
  }
  return { bloquear: false };
}
