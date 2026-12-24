// Logica del hook proteger-ramas (CLAUDE.md regla 2). Decide si un comando Bash
// escribe ficheros de un repositorio cuya rama activa es main o develop.
// Consulta inyectada para poder probar: ramaDe(dir) -> rama o null si `dir`
// no esta en un repositorio git.
//
// Decision (issue #88, M5 y M6): se AMPLIA la lista de escrituras conocidas
// (GIT_ESCRITURA, ficherosDe) en vez de pasar a una allowlist en rama protegida.
// Una allowlist rompe el flujo del orquestador del checkout principal (en main:
// git fetch/status/log/worktree, gh, npm test, ls, cat, node --test...) ante
// cualquier orden nueva; ampliar la denylist solo bloquea lo que escribe. Las
// ordenes de fichero (rm, mkdir, chmod, patch, ln, dd, curl -o, tar x, rsync)
// bloquean solo si el destino resuelve a una rama protegida. python/node/perl/
// ruby con -c/-e/-i/-p no declaran destino: se bloquean si el cwd esta en rama
// protegida (destino '.'). Limites conocidos: `python3 - <<EOF`, scripts
// ejecutados por ruta y `>"f"` frente a `">f"` (el parser comun marca ambos como
// token citado) no se distinguen; en el segundo caso se bloquea por prudencia.
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, resolve } from 'node:path';
import { SHELLS, analizarShell, nombreComando, quitarPrefijos, segmentar, unirDir } from './bash.mjs';

export const RAMAS_PROTEGIDAS = new Set(['main', 'develop']);
const GIT_OPCIONES_CON_VALOR = new Set(['-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path']);
const GIT_ESCRITURA = new Set([
  'commit', 'cherry-pick', 'revert', 'am', 'apply',
  'checkout', 'switch', 'reset', 'rebase', 'pull', 'update-ref', 'restore', 'clean', 'mv', 'rm',
]);
// `git branch` solo escribe con estas opciones (--show-current y --list no).
const BRANCH_ESCRIBE = /^(--force|--delete|--move|--copy|-[a-zA-Z]*[fdDmMcC][a-zA-Z]*)$/;
const INTERPRETES = /^(python[\d.]*|node|nodejs|perl|ruby)$/;
// Opcion de codigo en linea o de edicion en sitio, por interprete.
function interpreteEscribe(cmd, args) {
  const cluster = cmd.startsWith('python') ? /^-[a-zA-Z]*c/ : /^-[a-zA-Z]*[eipn]/;
  return args.some((a) => cluster.test(a) || a === '--eval' || a === '--print');
}

function directorioExistente(ruta) {
  let d = ruta;
  while (!existsSync(d) && dirname(d) !== d) d = dirname(d);
  return d;
}

// Expande `~`, `$HOME` y las variables asignadas antes en el mismo comando
// (`D=/tmp/x; echo > $D/f`). Devuelve null si queda una expansion sin resolver.
function expandirRuta(ruta, vars) {
  // Si el propio comando redefine HOME, `~` y `$HOME` apuntan ahi.
  const home = Object.hasOwn(vars, 'HOME') ? vars.HOME : homedir();
  // `~usuario/` no se resuelve: se trata como expansion sin resolver.
  if (/^~[^/]/.test(ruta)) return null;
  let r = ruta.replace(/^~(?=\/|$)/, home);
  r = r.replace(/\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)/g, (m, a, b) => {
    const nombre = a ?? b;
    if (Object.hasOwn(vars, nombre)) return vars[nombre];
    if (nombre === 'HOME') return home;
    if (nombre === 'TMPDIR' || nombre === 'TMP') return process.env[nombre] ?? '/tmp';
    return m;
  });
  return /[$`]/.test(r) ? null : r;
}

function ramaProtegidaDeRuta(ruta, cwd, ramaDe, vars = {}) {
  const base = cwd ?? process.cwd();
  const expandida = expandirRuta(ruta, vars);
  if (expandida === null) {
    // Sin resolver no se sabe donde escribe. Solo se permite si el directorio
    // actual esta en una rama de trabajo (el worktree del propio agente);
    // en main, develop o fuera de un repo se bloquea.
    const rama = ramaDe(directorioExistente(base));
    return rama && !RAMAS_PROTEGIDAS.has(rama) ? null : { rama: rama ?? 'desconocida', sinResolver: true };
  }
  const abs = resolve(base, expandida);
  // '.' es el propio directorio actual (no su padre).
  const dir = directorioExistente(existsSync(abs) && ruta !== '.' ? dirname(abs) : abs);
  const rama = ramaDe(dir);
  return rama && RAMAS_PROTEGIDAS.has(rama) ? { rama, sinResolver: false } : null;
}

function motivoRuta(accion, ruta, r) {
  return r.sinResolver
    ? `${accion} '${ruta}' con una expansion que no se puede resolver, fuera de una rama de trabajo (rama ${r.rama}). Escribe la ruta literal`
    : `${accion} '${ruta}' en la rama protegida ${r.rama}`;
}

// Formas de asignar o de ejecutar condicionalmente que el hook no sigue:
// read, declare, printf -v, for, `+=`, subshells y `$(...)`, `||`, `&&`.
// Si aparece alguna, ninguna variable se da por resuelta.
const ASIGNACION_OPACA =
  /\b(read|declare|typeset|local|readonly|mapfile|readarray|for|select|eval|let)\b|printf\s+-v|\+=|\(|\|\||&&/;

// Asignaciones al inicio de un segmento (`D=/x` o `export D=/x`). Una variable
// asignada dos veces queda indeterminada.
function registrarAsignaciones(tokens, vars, vistas) {
  let i = nombreComando(tokens[0] ?? '') === 'export' ? 1 : 0;
  for (; i < tokens.length; i++) {
    const m = /^([A-Za-z_]\w*)=(.*)$/.exec(tokens[i]);
    if (!m) break;
    const nombre = m[1];
    const valor = expandirRuta(m[2], vars);
    if (vistas.has(nombre) || valor === null) delete vars[nombre];
    else vars[nombre] = valor;
    vistas.add(nombre);
  }
}

// Destinos de redirecciones (> y >>) sin comillas; ignora duplicados de fd (>&2).
// `destinoPipe`: primer token del segmento siguiente cuando el actual acaba en
// `>`/`>>` sin destino (`>|` lo parte el parser en `>` y una tuberia).
function destinosRedireccion(tokens, destinoPipe = '') {
  const destinos = [];
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (tokens.citado?.[i]) {
      // Un token citado es argumento (`">"`, `"a > b"`), salvo que sea un
      // operador con el destino citado pegado (`>"f"` llega como `>f`).
      if (!/^\d*>>?[^\s&>|]+$/.test(t)) continue;
    }
    const idx = t.indexOf('>');
    if (idx < 0) continue;
    let destino = t.slice(idx).replace(/^>>?\|?/, '');
    if (destino === '') destino = tokens[i + 1] ?? (i === tokens.length - 1 ? destinoPipe : '');
    if (destino === '' || destino.startsWith('&')) continue;
    destinos.push(destino);
  }
  return destinos;
}

function ficherosDe(cmd, args) {
  const posicionales = args.filter((a) => !a.startsWith('-'));
  if (cmd === 'sed') {
    const enSitio = args.some((a) => a === '--in-place' || a.startsWith('--in-place=') || /^-[a-zA-Z]*i/.test(a));
    if (!enSitio) return [];
    const conScript = args.some((a) => a === '-e' || a === '-f' || a.startsWith('--expression'));
    return conScript ? posicionales : posicionales.slice(1);
  }
  if (cmd === 'tee') return posicionales;
  if (cmd === 'cp' || cmd === 'mv' || cmd === 'install') return posicionales.slice(-1);
  if (cmd === 'touch' || cmd === 'truncate') return posicionales;
  if (cmd === 'rm' || cmd === 'rmdir' || cmd === 'mkdir') return posicionales;
  if (cmd === 'chmod' || cmd === 'chown' || cmd === 'chgrp') return posicionales.slice(1);
  if (cmd === 'patch') return ['.', ...posicionales];
  if (cmd === 'ln') return posicionales.length >= 2 ? posicionales.slice(-1) : ['.'];
  if (cmd === 'rsync') return posicionales.slice(-1);
  if (cmd === 'dd') return args.filter((a) => a.startsWith('of=')).map((a) => a.slice(3));
  if (cmd === 'curl') return destinosCurl(args);
  if (cmd === 'tar') return destinosTar(args);
  if (INTERPRETES.test(cmd) && interpreteEscribe(cmd, args)) return ['.'];
  return [];
}

function destinosCurl(args) {
  const destinos = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === '-o' || a === '--output' || a === '--output-dir') destinos.push(args[++i] ?? '.');
    else if (a.startsWith('--output=')) destinos.push(a.slice(9));
    else if (a.startsWith('--output-dir=')) destinos.push(a.slice(13));
    else if (a === '--remote-name' || a === '--remote-name-all' || a === '--remote-header-name') destinos.push('.');
    else if (/^-[a-zA-Z]*[OJ]/.test(a)) destinos.push('.');
    else if (/^-o./.test(a)) destinos.push(a.slice(2));
  }
  return destinos;
}

// `tar x`: extrae en `-C dir` o `--directory dir`, o en el cwd.
function destinosTar(args) {
  const extrae = args.some((a, i) => a === '--extract' || a === '--get' || /^-[a-zA-Z]*x/.test(a) || (i === 0 && /^[a-zA-Z]*x[a-zA-Z]*$/.test(a)));
  if (!extrae) return [];
  const destinos = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '-C' || args[i] === '--directory') destinos.push(args[++i] ?? '.');
    else if (args[i].startsWith('--directory=')) destinos.push(args[i].slice(12));
    else if (/^-C./.test(args[i])) destinos.push(args[i].slice(2));
  }
  return destinos.length ? destinos : ['.'];
}

// Rutas que solo edita el usuario (CLAUDE.md, Subagentes): `.claude/` y `.githooks/`
// de la raiz del proyecto. Con la raiz desconocida se exige el segmento tras `/`
// o al inicio, sin tocar `~/.claude` ni `docs/.claude-notas.md`.
const RESERVADA = /(^|\/)\.(claude|githooks)(\/|$)/;
function esRutaReservada(ruta, cwd, vars) {
  const e = expandirRuta(ruta, vars);
  if (e === null) return RESERVADA.test(ruta);
  const abs = resolve(cwd ?? process.cwd(), e);
  const raiz = process.env.CLAUDE_PROJECT_DIR;
  if (!raiz) return RESERVADA.test(abs);
  const rel = abs === raiz ? '' : abs.startsWith(`${raiz}/`) ? abs.slice(raiz.length + 1) : null;
  return rel !== null && /^\.(claude|githooks)(\/|$)/.test(rel);
}

function evaluarGit(args, dir, ramaDe, vars = {}) {
  let i = 0;
  while (i < args.length && args[i].startsWith('-')) {
    if (args[i] === '-C') dir = unirDir(dir, args[i + 1] ?? '');
    if (GIT_OPCIONES_CON_VALOR.has(args[i])) i++;
    i++;
  }
  let sub = args[i];
  if (sub !== undefined && /[$`]/.test(sub)) {
    // Subcomando con expansion (`git $C -m x`): se resuelve con las variables
    // conocidas; si no, no se sabe si escribe y se bloquea en rama protegida.
    const valor = expandirRuta(sub, vars);
    if (valor === null) {
      const rama = ramaDe(dir ?? process.cwd());
      return rama && RAMAS_PROTEGIDAS.has(rama) ? `git con subcomando no verificable '${sub}' en la rama protegida ${rama}` : null;
    }
    sub = valor.split(/\s+/).filter(Boolean)[0];
  }
  const resto = args.slice(i + 1);
  const escribe =
    GIT_ESCRITURA.has(sub) ||
    (sub === 'merge' && !args.includes('--ff-only') && !args.includes('--abort')) ||
    (sub === 'branch' && resto.some((a) => BRANCH_ESCRIBE.test(a))) ||
    (sub === 'stash' && !['list', 'show'].includes(resto[0]));
  if (!escribe) return null;
  const rama = ramaDe(dir ?? process.cwd());
  return rama && RAMAS_PROTEGIDAS.has(rama) ? `git ${sub} en la rama protegida ${rama}` : null;
}

// `vistasExternas`: variables ya asignadas en el shell exterior. Si el codigo
// interior (`sh -c "D=/tmp; echo > $D/f"`) las reasigna, quedan sin resolver,
// porque con comillas dobles el exterior las expande antes.
export function evaluarBash(comando, cwdInicial, ramaDe, profundidad = 0, vistasExternas = []) {
  if (profundidad > 5) return 'anidamiento de shells demasiado profundo';
  let cwd = cwdInicial;
  const vars = {};
  const vistas = new Set(vistasExternas);
  const fiable = !ASIGNACION_OPACA.test(comando);
  let cwdDesconocido = false;
  const segmentos = segmentar(comando);
  for (const [n, crudo] of segmentos.entries()) {
    if (fiable) registrarAsignaciones(crudo, vars, vistas);
    let tokens = quitarPrefijos(crudo);
    const siguiente = segmentos[n + 1];
    const destinoPipe = siguiente?.operador === '|' ? (siguiente[0] ?? '') : '';
    for (const destino of destinosRedireccion(crudo, destinoPipe)) {
      if (cwdDesconocido && !/^[/~$]/.test(destino)) return `redireccion a '${destino}' tras un cd sin resolver. Escribe la ruta literal`;
      if (esRutaReservada(destino, cwd, vars)) return `redireccion a '${destino}' en ruta reservada (.claude/.githooks): la edita el usuario`;
      const r = ramaProtegidaDeRuta(destino, cwd, ramaDe, vars);
      if (r) return motivoRuta('redireccion a', destino, r);
    }
    if (tokens.length === 0) continue;
    if (/[$`]/.test(tokens[0])) {
      // Comando con expansion (`$G commit`): se resuelve con las variables
      // conocidas; si no, solo se permite en una rama de trabajo.
      const valor = expandirRuta(tokens[0], vars);
      if (valor === null) {
        const r = ramaProtegidaDeRuta(tokens[0], cwd, ramaDe, vars);
        if (r) return motivoRuta('comando', tokens[0], r);
      } else {
        const t = [...valor.split(/\s+/).filter(Boolean), ...tokens.slice(1)];
        t.citado = [...valor.split(/\s+/).filter(Boolean).map(() => false), ...(tokens.citado?.slice(1) ?? [])];
        t.heredocs = tokens.heredocs;
        tokens = t;
      }
    }
    const cmd = nombreComando(tokens[0] ?? '');
    const args = tokens.slice(1).filter((a, i) => !/>/.test(a) || tokens.citado?.[i + 1]);
    if (cmd === 'cd') {
      const destino = expandirRuta(args[0] ?? '', vars);
      if (destino === null) cwdDesconocido = true;
      else cwd = unirDir(cwd, destino);
      continue;
    }
    const gitEscribe = cmd === 'git' && evaluarGit(args, cwd, () => 'develop') !== null;
    if (cwdDesconocido && (gitEscribe || ficherosDe(cmd, args).length > 0)) {
      return `${cmd} tras un cd sin resolver: no se sabe en que rama escribe. Escribe la ruta literal`;
    }
    if (SHELLS.has(cmd)) {
      const shell = analizarShell(args);
      const codigos = shell.tipo === 'c' || shell.tipo === 'herestring' ? [shell.codigo] : shell.tipo === 'stdin' ? tokens.heredocs : [];
      for (const codigo of codigos) {
        const motivo = evaluarBash(codigo, cwd, ramaDe, profundidad + 1, [...vistas]);
        if (motivo) return motivo;
      }
      continue;
    }
    if (cmd === 'git') {
      const motivo = evaluarGit(args, cwd, ramaDe, vars);
      if (motivo) return motivo;
      continue;
    }
    for (const fichero of ficherosDe(cmd, args)) {
      if (esRutaReservada(fichero, cwd, vars)) return `${cmd} escribe '${fichero}' en ruta reservada (.claude/.githooks): la edita el usuario`;
      const r = ramaProtegidaDeRuta(fichero, cwd, ramaDe, vars);
      if (r) return motivoRuta(`${cmd} escribe`, fichero, r);
    }
  }
  return null;
}
