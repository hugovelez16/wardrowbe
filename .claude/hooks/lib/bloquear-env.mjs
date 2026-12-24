// Logica del hook bloquear-env (CLAUDE.md regla 9). Red de seguridad: la
// barrera real es permissions.deny de .claude/settings.json.
// Protege .env* (salvo .env.example), backend/keys/, *.pem, *.key y claves SSH.
import { existsSync, readdirSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { isAbsolute, join, relative, resolve } from 'node:path';
import { SHELLS, analizarShell, nombreComando, quitarPrefijos, segmentar, unirDir } from './bash.mjs';

const NOMBRES_CLAVE = /^(id_rsa|id_ecdsa|id_ed25519|id_dsa)$/;

export function esSensible(ruta) {
  const limpia = String(ruta).replace(/^["']|["']$/g, '');
  const segs = limpia.split(/[\\/]+/).filter(Boolean);
  const nombre = segs.at(-1) ?? '';
  if (/^\.env([.*?[].*)?$/.test(nombre) && nombre !== '.env.example') return true;
  if (/\.(pem|key|p12|pfx)$/i.test(nombre) || NOMBRES_CLAVE.test(nombre)) return true;
  // Cualquier id_* de un directorio .ssh es clave privada, salvo la publica.
  if (segs.at(-2) === '.ssh' && nombre.startsWith('id_') && !nombre.endsWith('.pub')) return true;
  for (let i = 0; i < segs.length; i++) {
    if (segs[i] === 'keys' && (i === 0 || segs[i - 1] === 'backend')) return true;
  }
  return false;
}

// Glob de shell (por segmento, sin globstar) a expresion regular. Un segmento
// que empieza por comodin no casa con un nombre que empieza por punto.
function segmentoARegex(segOriginal, { punto = false } = {}) {
  // El prefijo se calcula con el segmento original: un segmento que empieza por
  // punto literal debe poder casar con ficheros ocultos aunque se colapse.
  const prefijo = !punto && /^[*?[]/.test(segOriginal) ? '(?!\\.)' : '';
  // Mas de dos comodines (`*` o una clase) dan backtracking exponencial (ReDoS)
  // contra nombres largos: se toma como "cualquier cosa" (superconjunto).
  const comodines = (segOriginal.match(/\*/g) ?? []).length + (/\[.*\]/.test(segOriginal) ? 1 : 0);
  const seg = comodines > 2 ? '*' : segOriginal;
  let r = '';
  const primero = seg.indexOf('[');
  const ultimo = seg.lastIndexOf(']');
  for (let i = 0; i < seg.length; i++) {
    const c = seg[i];
    if (c === '*') r += '[^/]*';
    else if (c === '?') r += '[^/]';
    else if (c === '[' && i === primero && ultimo > primero) {
      // Sin parsear clases: el tokenizador elimina las `\` y la sintaxis de
      // clases ([[:x:]], [[.x.]], `]` inicial, rangos invertidos) es demasiado
      // ambigua. Todo el tramo desde el primer `[` hasta el ultimo `]` se toma
      // como "cualquier cosa" (superconjunto): puede sobre-bloquear, nunca
      // dejar pasar un nombre que bash expandiria a una ruta protegida.
      r += '[^/]*';
      i = ultimo;
    } else r += c.replace(/[.+^${}()|[\]\\]/g, '\\$&'); // `[` sin `]` posterior es literal en bash
  }
  try {
    return new RegExp(`^${prefijo}${r}$`);
  } catch {
    // Clase de caracteres invalida (p. ej. `[z-a]` o codigo en linea): bash
    // la trata como texto literal, asi que el segmento casa solo consigo mismo.
    return new RegExp(`^${seg.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`);
  }
}

const tieneComodin = (t) => /[*?[]/.test(t);

// Muestras de rutas protegidas contra las que se prueba un glob aunque no
// existan en disco (otro worktree o el checkout principal si las tiene).
const MUESTRAS = [
  '.env', '.env.local', '.env.production.local', '.env.swarm',
  'backend/.env', 'frontend/.env', 'frontend/.env.local',
  'backend/keys', 'backend/keys/private.pem', 'backend/keys/jwt_private.pem',
];

// Nombres protegidos que puede casar el ULTIMO segmento de un glob. `.env`
// (salvo `.env.example`, que no casa con ninguno) es un nombre con punto, asi
// que `*` solo no lo casa; `.pem` y `.key` solo cuentan si el segmento aporta
// algun literal (`*.pem`, no `*` ni `[abc]`) para no bloquear `ls *`.
const BASES_ENV = ['.env', '.env.local', '.env.production.local', '.env.swarm'];
const BASES_CLAVE = ['private.pem', 'server.key'];

// Un glob cuyo ultimo segmento puede casar un nombre protegido se bloquea sin
// importar los segmentos anteriores (`../*/.env*`) ni que exista en disco.
function ultimoSegmentoProtegido(patron) {
  const partes = patron.replace(/^\.\//, '').split('/').filter(Boolean);
  if (partes.length === 0) return false;
  const ultimo = partes.at(-1);
  if (!tieneComodin(ultimo)) return false;
  const re = segmentoARegex(ultimo);
  if (BASES_ENV.some((n) => re.test(n))) return true;
  // Segmento `keys` con comodines, o contenido de un directorio `keys`.
  const previo = partes.at(-2);
  if (previo === 'keys' || (previo && /[^*?[\]]/.test(previo) && segmentoARegex(previo).test('keys'))) return true;
  const literal = ultimo.replace(/\[.*\]/s, '').replace(/[*?[\]]/g, '');
  return literal.length > 0 && (re.test('keys') || BASES_CLAVE.some((n) => re.test(n)));
}

function globCasaMuestra(patron, { punto = false, globstar = false } = {}) {
  const limpio = patron.replace(/^\.\//, '');
  const partes = limpio.split('/').filter(Boolean);
  if (partes.length === 0) return false;
  for (const muestra of MUESTRAS) {
    const ms = muestra.split('/');
    if (globstar) {
      const re = new RegExp(
        '^' +
          partes
            .map((p) => (p === '**' ? '.*' : segmentoARegex(p, { punto }).source.replace(/^\^|\$$/g, '')))
            .join('/') +
          '$',
      );
      if (re.test(muestra) || re.test(ms.at(-1))) return true;
      continue;
    }
    if (ms.length !== partes.length) continue;
    if (partes.every((p, i) => segmentoARegex(p, { punto }).test(ms[i]))) return true;
  }
  return false;
}

// Expande un glob contra el disco (como bash, sin dotglob ni globstar) y dice
// si alguna coincidencia es sensible. Limitado para no recorrer el disco.
function globCasaEnDisco(patron, cwd) {
  const absoluto = isAbsolute(patron);
  const partes = patron.split('/').filter((p) => p && p !== '.');
  let actuales = [absoluto ? '/' : cwd ?? process.cwd()];
  let visitados = 0;
  for (const p of partes) {
    const siguientes = [];
    for (const dir of actuales) {
      if (!tieneComodin(p)) {
        const ruta = join(dir, p);
        if (existsSync(ruta)) siguientes.push(ruta);
        continue;
      }
      let entradas = [];
      try {
        entradas = readdirSync(dir);
      } catch {
        continue;
      }
      const re = segmentoARegex(p);
      for (const e of entradas) {
        if (++visitados > 5000) return true;
        if (re.test(e)) siguientes.push(join(dir, e));
      }
    }
    actuales = siguientes;
    if (actuales.length === 0) return false;
  }
  return actuales.some((r) => esSensible(r));
}

// Ruta protegida incrustada en un token mayor, p. ej. el codigo de
// `python3 -c 'open(".env")'` o `node -e 'fs.readFileSync(".env")'`.
const INCRUSTADA = /(^|[^\w.-])\.env(?!\.example)(?![\w-])|backend\/keys\/|\.pem(?![\w.])|\/proc\/[^\s'"]*\/environ/;

// Globs que pueden expandir a una clave privada de ~/.ssh (`id_*`, `*`) o a
// /proc/<pid>/environ (`/proc/self/e*`). Los `.pub` quedan fuera.
const CLAVES_SSH = ['id_rsa', 'id_ecdsa', 'id_ed25519', 'id_dsa'];
function globPeligrosoFijo(patron) {
  const segs = patron.split('/').filter(Boolean);
  const ultimo = segs.at(-1);
  if (!ultimo || !tieneComodin(ultimo)) return false;
  const previo = segs.at(-2);
  if (previo && (previo === '.ssh' || (tieneComodin(previo) && segmentoARegex(previo, { punto: true }).test('.ssh')))) {
    const re = segmentoARegex(ultimo);
    if (CLAVES_SSH.some((n) => re.test(n))) return true;
  }
  const iProc = segs.indexOf('proc');
  if (iProc >= 0 && segs.length - iProc >= 3 && segmentoARegex(ultimo).test('environ')) return true;
  return false;
}

export function tokenProtegido(token, cwd, { punto = false } = {}) {
  if (INCRUSTADA.test(String(token))) return String(token);
  if (globPeligrosoFijo(String(token))) return String(token);
  // Valor pegado a una opcion corta: `-f.env`, `-o./.env`.
  const pegado = /^-[A-Za-z]+(.+)$/.exec(String(token))?.[1];
  for (const pieza of [token, pegado, ...String(token).split(/[=:,<>]+/)]) {
    if (!pieza) continue;
    if (esSensible(pieza)) return pieza;
    if (tieneComodin(pieza) && (globCasaMuestra(pieza, { punto }) || ultimoSegmentoProtegido(pieza) || globCasaEnDisco(pieza, cwd))) return pieza;
  }
  return null;
}

const expandirHome = (r) => (r === '~' || r.startsWith('~/') ? join(homedir(), r.slice(1)) : r);

// Un directorio es peligroso para busquedas recursivas si es el cwd o un
// ancestro suyo, o si contiene alguna ruta protegida conocida.
export function directorioPeligroso(ruta, cwd) {
  const base = cwd ?? process.cwd();
  const abs = resolve(base, expandirHome(ruta || '.'));
  const rel = relative(abs, base);
  if (rel === '' || (!rel.startsWith('..') && !isAbsolute(rel))) return true;
  if (esSensible(abs)) return true;
  for (const m of ['.env', '.env.local', 'backend/.env', 'frontend/.env', 'frontend/.env.local', 'backend/keys', 'keys']) {
    if (existsSync(join(abs, m))) return true;
  }
  return false;
}

const esDirectorio = (ruta, cwd) => {
  try {
    return statSync(resolve(cwd ?? process.cwd(), expandirHome(ruta))).isDirectory();
  } catch {
    return false;
  }
};

// Indices de tokens cuyo valor es texto libre (mensajes), no rutas.
function indicesIgnorados(tokens) {
  const ign = new Set();
  const cmd = nombreComando(tokens[0] ?? '');
  const sub = tokens.slice(1).filter((t) => !t.startsWith('-'));
  // Filtros jq: `.estado` o `.env` ahi son campos JSON, no ficheros.
  if (cmd === 'gh') {
    for (let i = 1; i < tokens.length; i++) {
      if (['--jq', '-q', '--template'].includes(tokens[i])) ign.add(i + 1);
      else if (/^--(jq|template)=/.test(tokens[i])) ign.add(i);
    }
  }
  if (cmd === 'jq') {
    const DOS_VALORES = new Set(['--arg', '--argjson', '--slurpfile', '--rawfile']);
    for (let i = 1; i < tokens.length; i++) {
      if (DOS_VALORES.has(tokens[i])) i += 2;
      // Con -f (solo o combinado: -nf, -rf, -f.env) el filtro es un fichero:
      // no se ignora nada. -L toma una ruta de librerias como valor.
      else if (tokens[i] === '--from-file' || /^-[A-Za-z]*f/.test(tokens[i])) break;
      else if (tokens[i] === '-L') i++;
      else if (!tokens[i].startsWith('-')) {
        ign.add(i);
        break;
      }
    }
  }
  let conValor = null;
  if (cmd === 'git' && sub.some((t) => ['commit', 'tag', 'notes', 'stash', 'merge'].includes(t))) {
    conValor = { cortas: ['-m'], largas: ['--message'] };
  } else if (cmd === 'gh' && sub.some((t) => ['pr', 'issue', 'release', 'repo'].includes(t))) {
    conValor = { cortas: ['-b', '-t', '-n', '--notes'], largas: ['--body', '--title', '--notes'] };
  }
  if (!conValor) return ign;
  for (let i = 1; i < tokens.length; i++) {
    const t = tokens[i];
    if (conValor.cortas.includes(t) || conValor.largas.includes(t)) {
      ign.add(i + 1);
    } else if (conValor.largas.some((l) => t.startsWith(`${l}=`)) || /^-m./.test(t)) {
      ign.add(i);
    }
  }
  return ign;
}

const PUERTOS = /^\^(GATEWAY_PORT|POSTGRES_PORT|REDIS_PORT|COMPOSE_PROJECT_NAME)=$/;

// Comprobaciones permitidas sobre .env: existencia, conteo de una clave y
// lectura de puertos o del proyecto Compose.
function segmentoPermitido(t) {
  const cmd = nombreComando(t[0] ?? '');
  const env = (x) => x === '.env' || x === './.env';
  if ((cmd === 'test' && t.length === 3) && /^-[ef]$/.test(t[1]) && env(t[2])) return true;
  if (cmd === '[' && t.length === 4 && /^-[ef]$/.test(t[1]) && env(t[2]) && t[3] === ']') return true;
  if (cmd === 'grep' && t.length === 4 && t[1] === '-c' && /^\^[A-Z][A-Z0-9_]*=$/.test(t[2]) && env(t[3])) return true;
  if (cmd === 'grep' && t.length === 4 && t[1] === '-m1' && PUERTOS.test(t[2]) && env(t[3])) return true;
  return false;
}

function evaluarDocker(cmd, args) {
  const compose = cmd.endsWith('compose') || args.includes('compose');
  if (compose && args.includes('config')) return 'docker compose config imprime la configuracion con secretos';
  if (args.includes('inspect')) return 'docker inspect muestra variables de entorno';
  const i = args.findIndex((a) => a === 'exec' || a === 'run');
  if (i >= 0) {
    const resto = args.slice(i + 1).map((a) => nombreComando(a));
    if (resto.some((a) => ['env', 'printenv', 'sh', 'bash', 'zsh', 'dash', 'ash', 'export', 'declare'].includes(a))) {
      return 'shell o volcado de entorno dentro de un contenedor';
    }
    const interprete = resto.findIndex((a) => /^(python3?|node|perl|ruby)$/.test(a));
    if (interprete >= 0 && resto.slice(interprete + 1).some((a) => a === '-c' || a === '-e')) {
      return 'codigo en linea dentro de un contenedor';
    }
    if (args.some((a) => /\/proc\/[^ ]*environ/.test(a))) return 'lectura de /proc/*/environ';
  }
  return null;
}

// find/fd comparan patrones sin la regla del punto inicial de bash: '*env'
// casa con .env. Se bloquea cualquier patron que case con una ruta protegida.
function evaluarFind(cmd, args) {
  const patrones = [];
  for (let i = 0; i < args.length; i++) {
    if (/^-(i?name|i?path|wholename|iwholename|regex|iregex|g|glob)$/.test(args[i])) patrones.push(args[++i] ?? '');
    else if (cmd !== 'find' && !args[i].startsWith('-')) patrones.push(args[i]);
  }
  for (const p of patrones) {
    if (esSensible(p) || /env|keys|pem/i.test(p) || globCasaMuestra(p, { punto: true, globstar: true })) {
      return `${cmd} con patron '${p}' que casa con ficheros protegidos`;
    }
  }
  return null;
}

// Filtros que dejan fuera las rutas protegidas en grep -r / rg.
function grepConExclusion(args) {
  const valores = (re) =>
    args.flatMap((a, i) => {
      const m = re.exec(a);
      if (!m) return [];
      return [m[2] ?? args[i + 1] ?? ''];
    });
  const includes = valores(/^(--include)(?:=(.*))?$/);
  if (includes.length && includes.every((g) => !globCasaMuestra(g, { punto: true }))) return true;
  const excl = valores(/^(--exclude)(?:=(.*))?$/);
  const exclDir = valores(/^(--exclude-dir)(?:=(.*))?$/);
  return excl.some((g) => /\.env|\.e\*|^\.\*|^\*$/.test(g)) && exclDir.some((g) => /keys|^\*$/.test(g));
}

function rgConExclusion(args) {
  const globs = args.flatMap((a, i) => {
    const m = /^(-g|--glob|--iglob)(?:=(.*))?$/.exec(a);
    if (m) return [m[2] ?? args[i + 1] ?? ''];
    if (/^-g./.test(a)) return [a.slice(2)];
    return [];
  });
  if (args.some((a) => /^(-t|--type)(=|$)/.test(a) || /^-t./.test(a))) return true;
  const positivos = globs.filter((g) => !g.startsWith('!'));
  if (positivos.length && positivos.every((g) => !globCasaMuestra(g, { punto: true, globstar: true }))) return true;
  const negativos = globs.filter((g) => g.startsWith('!')).map((g) => g.slice(1));
  return negativos.some((g) => /\.env|\.e\*|^\.\*/.test(g)) && negativos.some((g) => /keys/.test(g));
}

function evaluarBusqueda(cmd, args, cwd) {
  const recursivo =
    cmd === 'rg' ||
    args.some((a) => a === '--recursive' || a === '-d' || /^-[A-Za-z]*[rR][A-Za-z]*$/.test(a) || a === '--directories=recurse');
  if (!recursivo) return null;
  const opcionesConValor = new Set(['-e', '-f', '-m', '-A', '-B', '-C', '-g', '--glob', '-t', '--type', '-T', '--type-not', '--include', '--exclude', '--exclude-dir', '-d']);
  const posicionales = [];
  let patronDado = args.some((a) => a === '-e' || a === '-f' || a.startsWith('--regexp') || a.startsWith('--file'));
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (opcionesConValor.has(a)) {
      i++;
      continue;
    }
    if (a.startsWith('-')) continue;
    if (!patronDado) {
      patronDado = true;
      continue;
    }
    posicionales.push(a);
  }
  const rutas = posicionales.length ? posicionales : ['.'];
  const peligrosas = rutas.filter((r) => esDirectorio(r, cwd) && directorioPeligroso(r, cwd));
  if (peligrosas.length === 0) return null;
  const excluye = cmd === 'rg' ? rgConExclusion(args) : grepConExclusion(args);
  if (excluye) return null;
  return `busqueda recursiva sobre '${peligrosas[0]}' sin excluir .env* y backend/keys`;
}

// Decodifica escapes de ANSI-C quoting / cadenas de codigo: \xHH, \NNN (octal),
// \uHHHH, \u{H..}, \UHHHHHHHH y los escapes de un caracter habituales.
const SIMPLES = { n: '\n', t: '\t', r: '\r', a: '\x07', b: '\b', f: '\f', v: '\v', e: '\x1b', '\\': '\\', "'": "'", '"': '"' };
function decodificarEscapes(s) {
  const cp = (n) => (n <= 0x10ffff ? String.fromCodePoint(n) : '');
  return s.replace(
    /\\(?:x([0-9a-fA-F]{1,2})|u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|([0-7]{1,3})|([\s\S]))/g,
    (m, x, ul, u, U, o, c) => {
      if (x !== undefined) return cp(parseInt(x, 16));
      if (ul !== undefined) return cp(parseInt(ul, 16));
      if (u !== undefined) return cp(parseInt(u, 16));
      if (U !== undefined) return cp(parseInt(U, 16));
      if (o !== undefined) return cp(parseInt(o, 8));
      return SIMPLES[c] ?? m;
    },
  );
}

// Texto decodificado como palabra de shell: sin comillas si es seguro, entre
// comillas simples si no; si trae una comilla simple no se puede reescribir.
function comoPalabra(texto) {
  if (/^[\w./-]*$/.test(texto)) return texto;
  return texto.includes("'") ? null : `'${texto}'`;
}

// Resuelve lo que el shell resuelve antes de ejecutar y el tokenizador no ve:
// `$'...'` (ANSI-C) y `$(printf '...')` / `` `printf '...'` `` con solo formato.
function normalizarComando(comando) {
  let actual = comando;
  for (let i = 0; i < 3; i++) {
    const siguiente = actual
      .replace(/\$'((?:[^'\\]|\\[\s\S])*)'/g, (m, c) => comoPalabra(decodificarEscapes(c)) ?? m)
      .replace(
        /\$\(\s*printf\s+(?:--\s+)?(?:'([^']*)'|"([^"$`\\]*)")\s*\)|`\s*printf\s+(?:--\s+)?(?:'([^'`]*)'|"([^"$`\\]*)")\s*`/g,
        (m, a, b, c, d) => comoPalabra(decodificarEscapes(a ?? b ?? c ?? d ?? '')) ?? m,
      );
    if (siguiente === actual) break;
    actual = siguiente;
  }
  return actual;
}

// Lectores de ficheros cuyos argumentos son rutas: una sustitucion de comandos
// ahi no se puede verificar.
const LECTORES = new Set(['cat', 'tac', 'head', 'tail', 'less', 'more', 'nl', 'od', 'xxd', 'hexdump', 'strings', 'base64', 'bat', 'source', '.', 'cp', 'mv']);
const sustitucionSinResolver = (t) => /\$\(|`/.test(t) || /\$$/.test(t);

const INTERPRETES = /^(python[\d.]*|node(js)?|perl|ruby)$/;
const ENV_PROTEGIDO = /(^|[^\w.-])\.env(?!\.example)(?![\w-])|\bid_(?:rsa|ecdsa|ed25519|dsa)\b(?!\.pub)|\.ssh\/id_(?!\w*\.pub)|backend\/keys|\.pem(?![\w.])|\/proc\/[^\s'"]*environ/;
// Construccion dinamica de nombres de fichero y funciones de acceso a ficheros.
const DINAMICA = /\bchr\s*\(|fromCharCode|fromCodePoint|\bjoin\s*\(|base64|b64|\bdecode\b|\bbytes\s*\(|getattr|__import__|\beval\b|\bunpack\b|['"`]\s*[+.]\s*['"`\w(]|[\w)\]]\s*\+\s*['"`]/;
const ACCESO = /open|read|\bfs\b|\bFile\b|\bIO\b|spawn|system|exec|popen|pathlib|\bPath\b|\bglob\b|require|import/;

// Reduce el codigo en linea a una forma comparable: escapes decodificados,
// chr(N) / String.fromCharCode(...) resueltos y literales contiguos unidos.
function normalizarCodigo(codigo) {
  const car = (n) => (n >= 0x20 && n < 0x7f && n !== 0x27 && n !== 0x5c ? String.fromCharCode(n) : '');
  const num = (s) => (/^0x/i.test(s) ? parseInt(s, 16) : parseInt(s, 10));
  let t = decodificarEscapes(codigo);
  t = t.replace(/\bchr\s*\(\s*(0x[0-9a-fA-F]+|\d+)\s*\)/g, (m, n) => `'${car(num(n))}'`);
  t = t.replace(/\bString\.fromCharCode\s*\(([^()]*)\)/g, (m, lista) => {
    const ns = lista.split(',').map((x) => x.trim());
    if (!ns.every((x) => /^(0x[0-9a-fA-F]+|\d+)$/.test(x))) return m;
    return `'${ns.map((x) => car(num(x))).join('')}'`;
  });
  for (let i = 0; i < 20; i++) {
    const s = t.replace(/(['"])([^'"\n]*)\1\s*[+.]?\s*(['"])([^'"\n]*)\3/, (m, q1, a, q3, b) => `'${a}${b}'`);
    if (s === t) break;
    t = s;
  }
  return t;
}

function evaluarInterprete(args) {
  if (!args.some((a) => /^-[A-Za-z]*[ceEp]$/.test(a) || a === '--eval' || a === '--print')) return null;
  const codigo = args.join(' ');
  if (ENV_PROTEGIDO.test(normalizarCodigo(codigo))) return 'codigo en linea que construye una ruta protegida';
  if (DINAMICA.test(codigo) && ACCESO.test(codigo)) return 'codigo en linea con nombre de fichero construido dinamicamente (no verificable)';
  return null;
}

export function evaluarBash(comandoOriginal, cwdInicial) {
  let cwd = cwdInicial;
  const comando = normalizarComando(comandoOriginal);
  const segmentos = segmentar(comando);
  const revisable = [];
  for (const crudo of segmentos) {
    const tokens = quitarPrefijos(crudo);
    // `env` a secas: quitarPrefijos lo trata como prefijo y no deja comando.
    if (tokens.length === 0 && tokens.prefijos?.includes('env')) return 'env sin comando vuelca el entorno (tokens)';
    const desfase = crudo.length - tokens.length;
    const ignorados = indicesIgnorados(tokens);
    const relevantes = crudo.filter((_, i) => !ignorados.has(i - desfase));
    revisable.push(...relevantes);
    if (tokens.length && nombreComando(tokens[0]) === 'cd') cwd = unirDir(cwd, tokens[1] ?? '');
    if (segmentoPermitido(tokens)) continue;
    for (const t of relevantes) {
      const objetivo = tokenProtegido(t, cwd);
      if (objetivo) return `acceso a '${objetivo}'`;
    }
    if (tokens.length) {
      const cmd = nombreComando(tokens[0]);
      const args = tokens.slice(1);
      let motivo = null;
      if (/^(docker|podman)(-compose)?$/.test(cmd)) motivo = evaluarDocker(cmd, args);
      else if (cmd === 'find' || cmd === 'fd' || cmd === 'fdfind' || cmd === 'locate') motivo = evaluarFind(cmd, args);
      else if (cmd === 'grep' || cmd === 'egrep' || cmd === 'fgrep' || cmd === 'rg') motivo = evaluarBusqueda(cmd, args, cwd);
      else if ((cmd === 'env' || cmd === 'printenv') && args.length === 0) motivo = `${cmd} sin argumentos vuelca el entorno (tokens)`;
      else if (INTERPRETES.test(cmd)) motivo = evaluarInterprete(args);
      else if (cmd === 'git' && args.includes('--no-index') && args.some((a) => a === 'grep' || a === 'diff')) {
        motivo = 'git grep/diff --no-index lee ficheros sin trackear, incluido .env';
      } else if (LECTORES.has(cmd) && args.some((a) => sustitucionSinResolver(a))) {
        motivo = `sustitucion de comandos en una ruta de ${cmd} (no verificable)`;
      }
      if (motivo) return motivo;
    }
    // El cuerpo de un heredoc solo se ejecuta si lo lee un shell (bash <<EOF).
    if (tokens.length && SHELLS.has(nombreComando(tokens[0]))) {
      for (const cuerpo of crudo.heredocs ?? []) {
        const motivo = evaluarBash(cuerpo, cwd);
        if (motivo) return `heredoc: ${motivo}`;
      }
      // `bash -c '...'` y here-strings: el codigo llega como un solo token y
      // hay que evaluarlo como comando (globs incluidos).
      const shell = analizarShell(tokens.slice(1));
      if ((shell.tipo === 'c' || shell.tipo === 'herestring') && shell.codigo) {
        const motivo = evaluarBash(shell.codigo, cwd);
        if (motivo) return `${nombreComando(tokens[0])} -c: ${motivo}`;
      }
      // Shell que lee de stdin sin heredoc visible (tuberia, here-string): no se
      // puede revisar lo que ejecuta. Mismo criterio que guardas-git.
      if (shell.tipo === 'stdin' && (crudo.heredocs ?? []).length === 0) {
        return `${nombreComando(tokens[0])} leyendo comandos de stdin no se puede revisar`;
      }
    }
  }
  const texto = revisable.join(' ');
  if (/[$`]/.test(texto) && /\.e|\benv\b|keys|\.pem/i.test(texto)) {
    return 'expansion de shell ($ o comillas invertidas) junto a una ruta protegida';
  }
  return null;
}

export function evaluarGrepTool(params, cwd) {
  const { path: ruta, glob, type } = params;
  if (typeof ruta === 'string' && esSensible(ruta)) return `acceso a '${ruta}'`;
  if (typeof glob === 'string' && glob) {
    if (esSensible(glob) || globCasaMuestra(glob, { punto: true, globstar: true })) return `glob '${glob}' casa con ficheros protegidos`;
    return null;
  }
  if (typeof type === 'string' && type) return null;
  const objetivo = typeof ruta === 'string' && ruta ? ruta : '.';
  if (esDirectorio(objetivo, cwd) && directorioPeligroso(objetivo, cwd)) {
    return `Grep sobre '${objetivo}' sin glob ni type que excluya .env* y backend/keys`;
  }
  return null;
}

export function evaluarEntrada(datos) {
  const { tool_name: herramienta, tool_input: params = {} } = datos;
  const cwd = typeof datos.cwd === 'string' ? datos.cwd : undefined;
  if (herramienta === 'Read' && typeof params.file_path === 'string') {
    return esSensible(params.file_path) ? `acceso a '${params.file_path}'` : null;
  }
  if (herramienta === 'Grep') return evaluarGrepTool(params, cwd);
  if (herramienta === 'Bash' && typeof params.command === 'string') return evaluarBash(params.command, cwd);
  return null;
}
