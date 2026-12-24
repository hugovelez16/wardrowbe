import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../../.claude/hooks/bloquear-env.mjs', import.meta.url));

function ejecutar(entrada) {
  return spawnSync('node', [script], { input: JSON.stringify(entrada), encoding: 'utf8' });
}

const casos = [
  ['Read', { file_path: '/x/.env' }, 2],
  ['Read', { file_path: '/x/.env.local' }, 2],
  ['Read', { file_path: '/x/.env.example' }, 0],
  ['Read', { file_path: '/x/docs/env.md' }, 0],
  ['Bash', { command: 'cat .env' }, 2],
  ['Bash', { command: 'grep KEY .env.production' }, 2],
  ['Bash', { command: 'cp .env.example .env.tmp' }, 2],
  ['Bash', { command: 'cat ./apps/.env' }, 2],
  ['Bash', { command: 'cat ".env"' }, 2],
  ['Bash', { command: 'cat .env.example' }, 0],
  ['Bash', { command: 'echo hola' }, 0],
  ['Bash', { command: 'cat .env*' }, 2],
  // Mas de dos comodines se colapsan (ReDoS) sin dejar de casar ficheros ocultos
  ['Bash', { command: 'cat .e*n*v*' }, 2],
  ['Bash', { command: 'cat .e*n*v*x*' }, 2],
  ['Bash', { command: 'cat .*e*n*v*' }, 2],
  ['Bash', { command: 'cat .[e]*n*v*' }, 2],
  ['Bash', { command: 'test -f .env && echo "existe" || echo "no existe"' }, 0],
  ['Bash', { command: "grep -c '^COMPOSE_PROJECT_NAME=' .env" }, 0],
  ['Bash', { command: "grep -m1 '^GATEWAY_PORT=' .env" }, 0],
  ['Bash', { command: "grep -m1 '^JWT_PRIVATE_KEY_PASSPHRASE=' .env" }, 2],
  ['Bash', { command: "grep '^INITIAL_ADMIN_PASSWORD=' .env" }, 2],
  ['Bash', { command: 'test -f .env && cat .env' }, 2],
  ['Bash', { command: "grep -c '^X=' .env; cat .env" }, 2],
  ['Bash', { command: './bin/orca-setup' }, 0],
  ['Grep', { pattern: 'KEY', path: '/x/.env' }, 2],
  ['Grep', { pattern: 'KEY', glob: '.env*' }, 2],
  ['Grep', { pattern: 'KEY', path: '/x/src', glob: '*.ts' }, 0],
  // Bypasses de la revision de seguridad: deben bloquearse.
  ['Bash', { command: 'cat .e?v' }, 2],
  ['Bash', { command: "cat '.e'nv" }, 2],
  ['Bash', { command: 'f=.en; cat ${f}v' }, 2],
  ['Bash', { command: 'source .env' }, 2],
  ['Bash', { command: 'cat backend/keys/private.pem' }, 2],
  ['Bash', { command: 'docker compose -f docker-compose.dev.yml config' }, 2],
  ['Bash', { command: 'docker compose exec backend printenv' }, 2],
  ['Bash', { command: 'grep -rn SECRET .' }, 2],
  ['Read', { file_path: '/x/backend/keys/private.pem' }, 2],
  ['Grep', { pattern: 'SECRET', path: process.cwd() }, 2],
  ['Bash', { command: `node -e 'fs.readFileSync(".env")'` }, 2],
  ['Bash', { command: `python3 -c 'print(open(".env").read())'` }, 2],
  ['Bash', { command: 'cat /proc/self/environ' }, 2],
  ['Bash', { command: 'printenv' }, 2],
  ['Bash', { command: 'env' }, 2],
  ['Bash', { command: "bash -c 'cat .e*'" }, 2],
  ['Bash', { command: 'bash <<< "cat .e*"' }, 2],
  ['Bash', { command: 'jq .x .env' }, 2],
  ['Bash', { command: 'jq -nf .env' }, 2],
  ['Bash', { command: 'jq -rf .env' }, 2],
  ['Bash', { command: 'jq -sf .env x.json' }, 2],
  ['Bash', { command: 'jq -f.env' }, 2],
  ['Bash', { command: 'jq --from-file .env' }, 2],
  ['Bash', { command: 'jq -n --rawfile a .env "$a"' }, 2],
  ['Bash', { command: "gh issue list --jq '.x' && cat .env" }, 2],
  // Falsos positivos: el flujo legitimo no se bloquea.
  // Issue #74: filtros jq con campos como `.estado` o `.env`.
  ['Bash', { command: `N=3; gh project item-list $N --format json --jq '.items[]|select(.estado=="X")'` }, 0],
  ['Bash', { command: "gh api repos/o/r --jq '.env'" }, 0],
  ['Bash', { command: "jq '.estado' datos.json" }, 0],
  ['Bash', { command: "bash -c 'ls docs'" }, 0],
  ['Bash', { command: 'env FOO=1 pytest' }, 0],
  ['Bash', { command: 'python3 -c "print(1)"' }, 0],
  ['Bash', { command: 'grep -rn envoltorio backend/src' }, 0],
  ['Bash', { command: 'git commit -m "docs: no leer .env"' }, 0],
  ['Bash', { command: 'gh issue comment 3 --body "revisa el .env"' }, 0],
  ['Bash', { command: './bin/migrate' }, 0],
  ['Bash', { command: 'cd backend && pytest tests/' }, 0],
  ['Bash', { command: 'grep -rn foo backend/src' }, 0],
  // Corchetes en codigo en linea o clases invalidas: literal, no excepcion.
  ['Bash', { command: `orca worktree list --json | python3 -I -c 'import json,sys;d=json.load(sys.stdin);ws=d["worktrees"];[print(w.get("id","")[-60:]) for w in ws]'` }, 0],
  ['Bash', { command: `python3 -c 'x=[1,2][-1:]'` }, 0],
  ['Bash', { command: 'cat [z-a].txt' }, 0],
  ['Bash', { command: `jq '.[0]' datos.json` }, 0],
  ['Bash', { command: `grep -c '[a-z]+' README.md` }, 0],
  // Sobre-bloqueos aceptados: cualquier tramo `[...]` se trata como comodin.
  ['Bash', { command: 'cat .e[z-a]nv' }, 2],
  ['Bash', { command: 'cat ../*/.e*' }, 2],
  ['Bash', { command: 'cat ../*/.e[n]v' }, 2],
  ['Bash', { command: 'cat ../../*/backend/keys/*' }, 2],
  ['Bash', { command: 'cat ../*/README.md' }, 0],
  ['Bash', { command: 'ls ../*/docs' }, 0],
  ['Bash', { command: 'ls *' }, 0],
  ['Bash', { command: 'git log [HEAD]' }, 0],
  // Siguen bloqueados.
  ['Bash', { command: 'cat .[[:alpha:]]nv' }, 2],
  ['Bash', { command: 'cat .e[[:lower:]]v' }, 2],
  ['Bash', { command: 'cat .e[[:alpha:]]v' }, 2],
  ['Bash', { command: 'cat .e[]n]v' }, 2],
  ['Bash', { command: 'cat .e[[.n.]]v' }, 2],
  ['Bash', { command: 'cat .e[[=n=]]v' }, 2],
  ['Bash', { command: 'cat *.p[[:alpha:]]m' }, 2],
  ['Bash', { command: 'cat .e[n\\]]v' }, 2],
  ['Bash', { command: 'cat .e[n\\\\]v' }, 2],
  ['Bash', { command: 'cat .e[z-an]v' }, 2],
  ['Bash', { command: 'cat .e[n]v' }, 2],
  ['Bash', { command: 'cat .en[v]' }, 2],
  ['Bash', { command: `python3 -c 'open(".env")'` }, 2],
  ['Bash', { command: 'cat backend/keys/[a-z]*.pem' }, 2],
  // Issue #88 (M8): ANSI-C quoting, sustitucion de comandos, codigo en linea
  // con nombres construidos, /proc/*/environ por glob, git grep --no-index y
  // claves privadas de ~/.ssh.
  ['Bash', { command: "cat $'\\056env'" }, 2],
  ['Bash', { command: "cat $'\\x2eenv'" }, 2],
  ['Bash', { command: "cat $'\\u002eenv'" }, 2],
  ['Bash', { command: "cat $'.\\145nv'" }, 2],
  ['Bash', { command: "echo $'a\\nb'" }, 0],
  ['Bash', { command: "echo $'hola\\tmundo'" }, 0],
  ['Bash', { command: `cat "$(printf '\\056env')"` }, 2],
  ['Bash', { command: `cat $(printf '\\056env')` }, 2],
  ['Bash', { command: 'cat `printf \'\\056env\'`' }, 2],
  ['Bash', { command: `cat "$(printf '%s' .env)"` }, 2],
  ['Bash', { command: `cat "$(foo)"` }, 2],
  ['Bash', { command: 'cat $(ls)' }, 2],
  ['Bash', { command: 'echo "$(date)"' }, 0],
  ['Bash', { command: 'git commit -m "$(date)"' }, 0],
  ['Bash', { command: `python3 -c "open(chr(46)+'env')"` }, 2],
  ['Bash', { command: `python3 -c "print(open(chr(0x2e)+chr(101)+chr(110)+chr(118)).read())"` }, 2],
  ['Bash', { command: `python3 -c "open('\\x2eenv')"` }, 2],
  ['Bash', { command: `python3 -c "open('.'+'env')"` }, 2],
  ['Bash', { command: `python3 -c "open(''.join(['.','e','n','v']))"` }, 2],
  ['Bash', { command: `node -e "require('fs').readFileSync('.'+'env')"` }, 2],
  ['Bash', { command: `node -e "require('fs').readFileSync(String.fromCharCode(46,101,110,118))"` }, 2],
  ['Bash', { command: `node -e "require('fs').readFileSync('\\u002eenv')"` }, 2],
  ['Bash', { command: `perl -e 'open(F, ".e"."nv"); print <F>'` }, 2],
  ['Bash', { command: `ruby -e 'puts File.read(".e"+"nv")'` }, 2],
  ['Bash', { command: `python3 -c "open(chr(105)+'d_rsa')"` }, 2],
  ['Bash', { command: `python3 -c "print(1+2)"` }, 0],
  ['Bash', { command: `python3 -c "print('a'+'b')"` }, 0],
  ['Bash', { command: `node -e "console.log(1)"` }, 0],
  ['Bash', { command: `node -e "console.log('a'+'b')"` }, 0],
  ['Bash', { command: `perl -e 'print "hola\\n"'` }, 0],
  ['Bash', { command: `ruby -e 'puts 1+1'` }, 0],
  ['Bash', { command: 'cat /proc/self/e*' }, 2],
  ['Bash', { command: 'cat /proc/self/en?iron' }, 2],
  ['Bash', { command: 'cat /proc/1/en[v]iron' }, 2],
  ['Bash', { command: 'cat /proc/*/environ' }, 2],
  ['Bash', { command: 'cat /proc/*/e*' }, 2],
  ['Bash', { command: 'cat /proc/12345/environ' }, 2],
  ['Bash', { command: 'cat /proc/cpuinfo' }, 0],
  ['Bash', { command: 'cat /proc/self/status' }, 0],
  ['Bash', { command: 'cat /proc/self/c*' }, 0],
  ['Bash', { command: 'git grep --no-index foo' }, 2],
  ['Bash', { command: 'git -C . grep --no-index -n foo' }, 2],
  ['Bash', { command: 'git grep foo' }, 0],
  ['Bash', { command: 'git grep -n foo -- apps' }, 0],
  ['Bash', { command: 'git status' }, 0],
  ['Bash', { command: 'git log --oneline' }, 0],
  ['Bash', { command: 'ls' }, 0],
  ['Bash', { command: 'npm test' }, 0],
  ['Bash', { command: 'cat README.md' }, 0],
  ['Bash', { command: 'cat ~/.ssh/id_rsa' }, 2],
  ['Bash', { command: 'cat ~/.ssh/id_ed25519' }, 2],
  ['Bash', { command: 'cat $HOME/.ssh/id_rsa' }, 2],
  ['Bash', { command: 'cat $HOME/.ssh/id_*' }, 2],
  ['Bash', { command: 'cat /home/*/.ssh/id_*' }, 2],
  ['Bash', { command: 'cat ~/.ssh/id_*' }, 2],
  ['Bash', { command: 'cat ~/.ssh/id_custom' }, 2],
  ['Bash', { command: 'cat ~/.ssh/id_rsa.pub' }, 0],
  ['Bash', { command: 'cat ~/.ssh/id_*.pub' }, 0],
  ['Bash', { command: 'ls ~/.ssh' }, 0],
];

for (const [tool_name, tool_input, codigo] of casos) {
  test(`${tool_name} ${JSON.stringify(tool_input)} -> exit ${codigo}`, () => {
    const r = ejecutar({ tool_name, tool_input });
    assert.equal(r.status, codigo, r.stderr);
    if (codigo === 2) assert.match(r.stderr, /\[ERROR\]/);
  });
}

test('un glob con muchos comodines no provoca backtracking exponencial (ReDoS)', () => {
  const inicio = Date.now();
  ejecutar({ tool_name: 'Bash', tool_input: { command: `cat ${'*a'.repeat(40)}b` } });
  assert.ok(Date.now() - inicio < 5000, 'el hook tarda demasiado con un glob de muchos comodines');
});

test('JSON invalido se bloquea (fail-closed)', () => {
  const r = spawnSync('node', [script], { input: 'no-json', encoding: 'utf8' });
  assert.equal(r.status, 2);
});
