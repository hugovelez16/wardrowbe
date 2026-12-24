// Logica pura del hook guardas-git (CLAUDE.md reglas 2 y 3, ADR-0002).
// Decide si un comando Bash debe bloquearse. Las consultas a git/gh se inyectan
// para poder probar sin red:
//   ramaActual(dir?)       rama de `dir` (o del directorio de la sesion)
//   checksEnVerde(pr?, repo?)
// Es una red de seguridad, no una barrera completa (docs/flujo/git.md).
import { SHELLS, analizarShell, nombreComando, quitarPrefijos, segmentar, unirDir } from './bash.mjs';

export { segmentar };

const PROTEGIDAS = new Set(['main', 'develop']);
const GIT_OPCIONES_CON_VALOR = new Set(['-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path']);
const PUSH_OPCIONES_CON_VALOR = new Set(['--repo', '-o', '--push-option', '--receive-pack', '--exec']);
// Opciones largas de git push que nunca se permiten. git acepta abreviaturas
// no ambiguas (`--forc`, `--mir`), asi que se compara por prefijo.
const PUSH_PROHIBIDAS = ['force', 'force-with-lease', 'force-if-includes', 'mirror', 'all', 'branches'];
const MERGE_OPCIONES_CON_VALOR = new Set([
  '-R', '--repo', '-t', '--subject', '-b', '--body', '-F', '--body-file', '-A', '--author-email', '--match-head-commit',
]);
const GH_API_OPCIONES_CON_VALOR = new Set([
  '-X', '--method', '-f', '--raw-field', '-F', '--field', '-H', '--header', '--input', '-q', '--jq', '-t', '--template',
  '--hostname', '--cache', '-p', '--preview',
]);
// Escrituras que saltan la proteccion de ramas: merges, refs, contenidos,
// cualquier cambio sobre /branches (incluida su proteccion), rulesets y reviews.
const GH_API_RUTAS_PELIGROSAS =
  /\/(merge|merges)(\/|$|\?)|\/git\/refs|\/contents(\/|$|\?)|\/branches(\/|$|\?)|\/rulesets(\/|$|\?)|\/pulls\/\d+\/reviews/;
const GRAPHQL_PELIGROSAS =
  /mergePullRequest|updateRef|createRef|deleteRef|createCommitOnBranch|mergeBranch|enablePullRequestAutoMerge|BranchProtectionRule|Ruleset/;
// Subcomandos de git que empujan sin pasar por `git push`.
const GIT_PUSH_ALTERNATIVOS = new Set(['send-pack', 'http-push']);
// Expansiones que impiden saber el destino real del push.
const EXPANSION = /[$`]/;

function opcionPushProhibida(a) {
  const m = /^--([a-z-]+)(=.*)?$/.exec(a);
  if (!m) return false;
  const nombre = m[1];
  return nombre.length >= 2 && PUSH_PROHIBIDAS.some((p) => p.startsWith(nombre));
}

function evaluarPush(args, dir, consultas) {
  const posicionales = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (PUSH_OPCIONES_CON_VALOR.has(a)) {
      i++;
      continue;
    }
    if (opcionPushProhibida(a)) return `opcion de push prohibida (${a})`;
    if (/^-[A-Za-z]+$/.test(a) && a.includes('f')) return `force-push prohibido (${a})`;
    if (!a.startsWith('-')) posicionales.push(a);
  }
  for (const p of posicionales) {
    if (EXPANSION.test(p)) return `destino de push con expansion de shell (${p}); escribe la rama literal`;
  }
  const refspecs = posicionales.slice(1);
  for (const r of refspecs) {
    if (r.startsWith('+')) return `force-push prohibido (refspec ${r})`;
  }
  if (refspecs.length === 0) {
    const rama = consultas.ramaActual(dir);
    return PROTEGIDAS.has(rama) ? `push desde la rama protegida ${rama}` : null;
  }
  for (const r of refspecs) {
    let destino = (r.includes(':') ? r.split(':').pop() : r).replace(/^refs\/heads\//, '');
    if (destino.includes('*')) return `refspec con comodin prohibido (${r})`;
    if (destino === 'HEAD' || destino === '@') destino = consultas.ramaActual(dir);
    if (PROTEGIDAS.has(destino)) return `push directo a ${destino}`;
  }
  return null;
}

function evaluarGit(args, dir, consultas) {
  let i = 0;
  // Una expansion en las opciones globales o en el subcomando impide saber que
  // ejecuta git (`git $P origin main`): se bloquea por no verificable.
  const noVerificable = (t) => `git no verificable (expansion de shell antes del subcomando: ${t})`;
  while (i < args.length && args[i].startsWith('-')) {
    if (EXPANSION.test(args[i])) return noVerificable(args[i]);
    if (GIT_OPCIONES_CON_VALOR.has(args[i]) && EXPANSION.test(args[i + 1] ?? '')) return noVerificable(args[i + 1]);
    if (args[i] === '-C') dir = unirDir(dir, args[i + 1] ?? '');
    if (args[i] === '-c' && /^alias\./i.test(args[i + 1] ?? '')) return 'alias de git en linea (-c alias.*) prohibido';
    if (args[i] === '-c' && /^core\.hookspath(=|$)/i.test(args[i + 1] ?? '')) {
      return 'core.hooksPath en linea (-c) prohibido';
    }
    if (GIT_OPCIONES_CON_VALOR.has(args[i])) i++;
    i++;
  }
  if (EXPANSION.test(args[i] ?? '')) return noVerificable(args[i]);
  if (args[i] === 'config') {
    const resto = args.slice(i + 1);
    const lectura = resto.some((a) => ['--get', '--get-all', '--get-regexp', '--list', '-l'].includes(a));
    for (const a of resto) {
      if (/^alias\./i.test(a) && !lectura) return 'git config alias.* prohibido';
      if (/^core\.hookspath(=|$)/i.test(a) && !lectura) return 'git config core.hooksPath prohibido';
    }
  }
  if (GIT_PUSH_ALTERNATIVOS.has(args[i])) return `git ${args[i]} prohibido: usa git push`;
  if (args[i] !== 'push') return null;
  return evaluarPush(args.slice(i + 1), dir, consultas);
}

function evaluarGhApi(args) {
  let metodo = null;
  let conCampos = false;
  let ruta = null;
  const valores = [];
  let lecturaFichero = false;
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    const largo = /^(--[a-z-]+)=(.*)$/.exec(a);
    const opcion = largo ? largo[1] : a;
    const valorEnLinea = largo ? largo[2] : /^-X(.+)$/.exec(a)?.[1];
    if (opcion === '-X' || opcion === '--method' || /^-X./.test(a)) {
      metodo = (valorEnLinea ?? args[++i] ?? '').toUpperCase();
    } else if (['-f', '--raw-field', '-F', '--field', '--input'].includes(opcion)) {
      conCampos = true;
      const valor = valorEnLinea ?? args[++i] ?? '';
      valores.push(valor);
      if ((opcion === '-F' || opcion === '--field') && /^[^=]*=@/.test(valor)) {
        lecturaFichero = true;
      }
    } else if (GH_API_OPCIONES_CON_VALOR.has(opcion)) {
      if (valorEnLinea === undefined) i++;
    } else if (!a.startsWith('-') && ruta === null) {
      ruta = a;
    }
  }
  if (ruta === null) return null;
  if (ruta === 'graphql') {
    if (lecturaFichero) return 'gh api graphql con campo @fichero: el contenido no se puede revisar';
    return valores.some((v) => GRAPHQL_PELIGROSAS.test(v)) ? 'mutacion graphql de ramas o merge prohibida' : null;
  }
  const efectivo = metodo ?? (conCampos ? 'POST' : 'GET');
  if (efectivo !== 'GET' && efectivo !== 'HEAD' && GH_API_RUTAS_PELIGROSAS.test(ruta)) {
    return `gh api ${efectivo} sobre ${ruta} prohibido`;
  }
  return null;
}

function evaluarGh(args, consultas) {
  let repo;
  const resto = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '-R' || args[i] === '--repo') repo = args[++i];
    else if (args[i].startsWith('--repo=')) repo = args[i].slice(7);
    else resto.push(args[i]);
  }
  if (resto[0] === 'api') return evaluarGhApi(resto.slice(1));
  if (resto[0] === 'workflow' && resto[1] === 'run') return 'gh workflow run prohibido (dispara workflows)';
  if (resto[0] !== 'pr' || resto[1] !== 'merge') return null;
  let pr;
  const margs = resto.slice(2);
  for (let i = 0; i < margs.length; i++) {
    const a = margs[i];
    if (MERGE_OPCIONES_CON_VALOR.has(a)) i++;
    else if (/^--(squash|rebase)(=|$)/.test(a) || /^-[a-z]*[sr][a-z]*$/.test(a)) {
      return `solo se admite merge commit (--merge), no ${a} (ADR-0002)`;
    } else if (/^--admin(=|$)/.test(a)) {
      return '--admin salta la proteccion de ramas (ADR-0002)';
    } else if (!a.startsWith('-') && pr === undefined) pr = a;
  }
  if (!consultas.checksEnVerde(pr, repo)) return 'hay checks que no estan en verde';
  return null;
}

const ASIGNACION = /^([A-Za-z_][A-Za-z0-9_]*)=(.*)$/s;
const VARIABLE = /^\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})$/;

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

// Sustituye `$VAR` / `${VAR}` (token entero) por su valor ya asignado en los
// tokens anteriores al subcomando de git; el resto queda tal cual.
function resolverVariablesGit(args, variables) {
  const salida = [];
  let sub = false;
  for (const t of args) {
    if (sub) {
      salida.push(t);
      continue;
    }
    const m = VARIABLE.exec(t);
    const valor = m ? variables.get(m[1] ?? m[2]) : undefined;
    if (valor === undefined) {
      salida.push(t);
      if (!t.startsWith('-') && !GIT_OPCIONES_CON_VALOR.has(salida[salida.length - 2] ?? '')) sub = true;
      continue;
    }
    for (const p of valor.split(/\s+/).filter(Boolean)) {
      salida.push(p);
    }
    if (!valor.trim().startsWith('-') && !GIT_OPCIONES_CON_VALOR.has(salida[salida.length - 2] ?? '')) sub = true;
  }
  return salida;
}

export function evaluarComando(comando, consultas, dirInicial, profundidad = 0) {
  if (profundidad > 5) return { bloquear: true, motivo: 'anidamiento de shells demasiado profundo' };
  let dir = dirInicial;
  const variables = new Map();
  for (let crudo of segmentar(comando)) {
    for (const cadena of comandosEmbebidos(crudo)) {
      const r = evaluarComando(cadena, consultas, dir, profundidad + 1);
      if (r.bloquear) return r;
    }
    let tokens = quitarPrefijos(crudo);
    // Resuelve `$VAR` en posicion de comando con asignaciones previas simples.
    for (let n = 0; n < 3 && tokens.length > 0; n++) {
      const m = VARIABLE.exec(tokens[0]);
      const valor = m ? variables.get(m[1] ?? m[2]) : undefined;
      if (valor === undefined) break;
      const pos = crudo.length - tokens.length;
      const nuevo = [...crudo.slice(0, pos), ...valor.split(/\s+/).filter(Boolean), ...crudo.slice(pos + 1)];
      nuevo.citado = nuevo.map(() => false);
      nuevo.heredocs = crudo.heredocs;
      nuevo.operador = crudo.operador;
      crudo = nuevo;
      tokens = quitarPrefijos(crudo);
    }
    if (tokens.length === 0) {
      // Segmento solo de asignaciones: se recuerdan las simples.
      for (const t of crudo) {
        const a = ASIGNACION.exec(t);
        if (a && !EXPANSION.test(a[2])) variables.set(a[1], a[2]);
        else if (a) variables.delete(a[1]);
      }
      continue;
    }
    const cmd = nombreComando(tokens[0]);
    const args = tokens.slice(1);
    let motivo = null;
    if (EXPANSION.test(tokens[0])) {
      motivo = `comando no verificable (expansion de shell en posicion de comando: ${tokens[0]})`;
    } else if (cmd === 'export') {
      for (const t of args) {
        const a = ASIGNACION.exec(t);
        if (a && !EXPANSION.test(a[2])) variables.set(a[1], a[2]);
        else if (a) variables.delete(a[1]);
      }
    } else if (cmd === 'cd') {
      dir = unirDir(dir, args[0] ?? '');
    } else if (SHELLS.has(cmd)) {
      const shell = analizarShell(args);
      if (shell.tipo === 'c' || shell.tipo === 'herestring') {
        const r = evaluarComando(shell.codigo, consultas, dir, profundidad + 1);
        if (r.bloquear) return r;
      } else if (shell.tipo === 'stdin') {
        for (const cuerpo of tokens.heredocs) {
          const r = evaluarComando(cuerpo, consultas, dir, profundidad + 1);
          if (r.bloquear) return r;
        }
        if (tokens.heredocs.length === 0) motivo = `${cmd} leyendo comandos de stdin no se puede revisar`;
      }
    } else if (cmd === 'eval') {
      const r = evaluarComando(args.join(' '), consultas, dir, profundidad + 1);
      if (r.bloquear) return r;
    } else if ((cmd === 'git' || cmd === 'gh') && tokens.prefijos?.includes('xargs')) {
      motivo = 'xargs con git o gh: los argumentos no se pueden revisar';
    } else if (cmd === 'git') {
      motivo = evaluarGit(resolverVariablesGit(args, variables), dir, consultas);
    } else if (cmd === 'gh') {
      motivo = evaluarGh(args, consultas);
    }
    if (motivo) return { bloquear: true, motivo };
  }
  return { bloquear: false };
}
