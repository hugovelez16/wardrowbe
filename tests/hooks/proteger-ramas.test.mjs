import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../../.claude/hooks/proteger-ramas.mjs', import.meta.url));
let repo;
let fuera;

function escribir(file_path) {
  return spawnSync('node', [script], {
    input: JSON.stringify({ tool_name: 'Write', tool_input: { file_path } }),
    encoding: 'utf8',
  });
}

function bash(command) {
  return spawnSync('node', [script], {
    input: JSON.stringify({ tool_name: 'Bash', cwd: repo, tool_input: { command } }),
    encoding: 'utf8',
  });
}

before(() => {
  repo = mkdtempSync(join(tmpdir(), 'pp-repo-'));
  fuera = mkdtempSync(join(tmpdir(), 'pp-fuera-'));
  execFileSync('git', ['init', '-q', '-b', 'main', repo]);
});

after(() => {
  rmSync(repo, { recursive: true, force: true });
  rmSync(fuera, { recursive: true, force: true });
});

test('bloquea escribir en main', () => {
  const r = escribir(join(repo, 'a.md'));
  assert.equal(r.status, 2);
  assert.match(r.stderr, /\[ERROR\]/);
});

test('bloquea escribir en un directorio nuevo estando en main', () => {
  assert.equal(escribir(join(repo, 'nuevo', 'dir', 'b.md')).status, 2);
});

test('bloquea escribir en develop', () => {
  execFileSync('git', ['-C', repo, 'switch', '-q', '-c', 'develop']);
  assert.equal(escribir(join(repo, 'a.md')).status, 2);
});

for (const comando of ['sed -i s/a/b/ a.md', 'echo x > a.md', 'echo x >> a.md', 'echo x | tee a.md', 'git commit -m x']) {
  test(`Bash en develop bloquea: ${comando}`, () => {
    assert.equal(bash(comando).status, 2);
  });
}

for (const comando of ['git status', 'git fetch origin', 'git log --oneline -3', './bin/dev', 'echo x > /tmp/fuera.txt']) {
  test(`Bash en develop permite: ${comando}`, () => {
    assert.equal(bash(comando).status, 0);
  });
}

// Issue #74: `~`, `$HOME` y variables asignadas en el mismo comando.
test('Bash en develop permite escribir en ~ y $HOME (fuera del repo)', () => {
  assert.equal(bash('echo x > ~/pp-fuera-74.md').status, 0);
  assert.equal(bash('sed -i s/a/b/ ~/pp-fuera-74.md').status, 0);
  assert.equal(bash('echo x > $HOME/pp-fuera-74.md').status, 0);
});

test('Bash en develop resuelve variables asignadas en el mismo comando', () => {
  assert.equal(bash(`D=${fuera}; echo x > $D/f.md`).status, 0);
  assert.equal(bash(`D=${fuera}; echo x > "\${D}/f.md"`).status, 0);
  assert.equal(bash(`D=${repo}; echo x > $D/a.md`).status, 2);
});

function bashEn(cwd, command) {
  return spawnSync('node', [script], {
    input: JSON.stringify({ tool_name: 'Bash', cwd, tool_input: { command } }),
    encoding: 'utf8',
  });
}

test('cd con variable se resuelve o bloquea las escrituras siguientes', () => {
  assert.equal(bashEn(fuera, `D=${repo}; cd $D; echo x > f.md`).status, 2);
  assert.equal(bashEn(fuera, 'cd $SIN_DEFINIR; echo x > f.md').status, 2);
  assert.equal(bashEn(fuera, 'cd $SIN_DEFINIR; git commit -m x').status, 2);
  assert.equal(bashEn(fuera, 'cd $SIN_DEFINIR; git status').status, 0);
});

test('reasignaciones y asignaciones opacas dejan la variable sin resolver', () => {
  for (const c of [
    `D=${repo}; (D=/tmp; true); echo x > $D/f.md`,
    `D=${repo}; true || D=/tmp; echo x > $D/f.md`,
    `read D <<< ${repo}; echo x > $D/f.md`,
    `printf -v D ${repo}; echo x > $D/f.md`,
    `D=/tmp; D+=/x; echo x > $D/f.md`,
    'echo x > $SIN_DEFINIR/f.md',
  ]) {
    assert.equal(bashEn(fuera, c).status, 2, c);
  }
});

test('Bash en develop respeta HOME redefinido y no resuelve ~usuario', () => {
  assert.equal(bash(`HOME=${repo}; echo x > ~/a.md`).status, 2);
  assert.equal(bash(`HOME=${repo}; echo x > $HOME/a.md`).status, 2);
  assert.equal(bash('echo x > ~root/a.md').status, 2);
});

test('Bash en develop permite $TMPDIR y bloquea reasignar dentro de sh -c', () => {
  assert.equal(bash('echo x > $TMPDIR/pp-74.txt').status, 0);
  assert.equal(bashEn(fuera, `D=${repo}; sh -c "D=/tmp; echo x > $D/f.md"`).status, 2);
});

test('Bash en develop bloquea una variable sin resolver y pide la ruta literal', () => {
  const r = bash('echo x > $SIN_DEFINIR/f.md');
  assert.equal(r.status, 2);
  assert.match(r.stderr, /ruta literal/);
});

test('permite escribir en una rama de trabajo', () => {
  execFileSync('git', ['-C', repo, 'switch', '-q', '-c', 'feat/1-x']);
  assert.equal(escribir(join(repo, 'nuevo', 'dir', 'b.md')).status, 0);
});

test('Bash en una rama de trabajo permite redirigir al repo', () => {
  assert.equal(bash('echo x > a.md').status, 0);
});

test('permite escribir fuera de un repo', () => {
  assert.equal(escribir(join(fuera, 'c.md')).status, 0);
});

function bashProyecto(command) {
  return spawnSync('node', [script], {
    input: JSON.stringify({ tool_name: 'Bash', cwd: repo, tool_input: { command } }),
    encoding: 'utf8',
    env: { ...process.env, CLAUDE_PROJECT_DIR: repo },
  });
}

for (const [comando, bloquea] of [
  ['echo x > .claude/hooks/a.mjs', true],
  ['tee .githooks/pre-push', true],
  ['cp a.md .claude/settings.json', true],
  ['echo x > docs/.claude-notas.md', false],
  ['echo x > a.md', false],
  ['echo x > ~/.claude/memo.md', false],
]) {
  test(`${bloquea ? 'bloquea' : 'permite'} Bash a ruta reservada: ${comando}`, () => {
    const r = bashProyecto(comando);
    assert.equal(r.status !== 0, bloquea, r.stderr);
  });
}

// Issue #88 (M5 y M6): bypasses de redireccion y de ordenes que escriben.
const CASOS_M5 = ['echo x >"f"', "echo x >'f'", 'echo x >| f', 'echo x >>"f"', 'echo x 2>"f"', 'echo x > f', 'echo x >> f'];
const CASOS_M6 = [
  `python3 -c "open('f','w').write('x')"`,
  `python -c "print(1)"`,
  `node -e "require('fs').writeFileSync('f','x')"`,
  `perl -pi -e 's/a/b/' f`,
  `ruby -e "File.write('f','x')"`,
  'dd if=/dev/zero of=f count=1',
  'ln -s /etc/passwd enlace',
  'rm f',
  'rm -rf dir',
  'patch -p1 -i x.patch',
  'curl -o f http://x.test',
  'curl -O http://x.test/f',
  'curl --output f http://x.test',
  'tar -xf a.tar',
  'tar xf a.tar',
  'tar --extract -f a.tar',
  'rsync -a a/ b/',
  'mkdir nuevo',
  'chmod +x f',
  'git checkout otra',
  'git switch otra',
  'git reset --hard HEAD~1',
  'git rebase origin/main',
  'git pull',
  'git update-ref refs/heads/main HEAD',
  'git branch -f main HEAD~1',
  'git branch -D otra',
  'git branch -M otra',
  'git restore f',
  'git clean -fd',
  'git mv a b',
  'git rm f',
  'git stash',
  'git stash pop',
  'git stash apply',
];
const PERMITIDOS = [
  'git status',
  'git log --oneline -3',
  'git fetch origin',
  'git diff',
  'git branch --show-current',
  'git branch --list',
  'git stash list',
  'git worktree add ../x -b feat/1-x origin/main',
  'ls -la',
  'cat a.md',
  'node --test tests/hooks/*.test.mjs',
  'python3 --version',
  'curl http://x.test',
  'tar -tf a.tar',
  'echo "a > b"',
  'echo ">"',
  'echo x > /tmp/pp-88.txt',
  'rm /tmp/pp-88.txt',
  'mkdir -p /tmp/pp-88',
  'gh pr view 1',
  'npm test',
];

function conRepo(rama, fn) {
  const dir = mkdtempSync(join(tmpdir(), 'pp-88-'));
  try {
    execFileSync('git', ['init', '-q', '-b', rama, dir]);
    fn(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test('M5 y M6: en main se bloquean los bypasses y en una rama de trabajo no', () => {
  conRepo('main', (dir) => {
    for (const c of [...CASOS_M5, ...CASOS_M6]) assert.equal(bashEn(dir, c).status, 2, `main: ${c}`);
  });
  conRepo('feat/88-x', (dir) => {
    for (const c of [...CASOS_M5, ...CASOS_M6]) assert.equal(bashEn(dir, c).status, 0, `trabajo: ${c}`);
  });
});

test('M6: comandos de lectura y del flujo del orquestador siguen permitidos en main', () => {
  conRepo('main', (dir) => {
    for (const c of PERMITIDOS) assert.equal(bashEn(dir, c).status, 0, c);
  });
});

test('M6: ordenes de fichero con destino fuera del repo se permiten desde main', () => {
  conRepo('main', (dir) => {
    for (const c of [`curl -o ${fuera}/f http://x.test`, `tar -xf a.tar -C ${fuera}`, `dd if=/dev/zero of=${fuera}/f`, `mkdir ${fuera}/n`]) {
      assert.equal(bashEn(dir, c).status, 0, c);
    }
    assert.equal(bashEn(dir, `tar -xf a.tar -C ${dir}/sub`).status, 2);
  });
});

test('expansion no resoluble en comando o subcomando git se bloquea en rama protegida', () => {
  conRepo('main', (dir) => {
    for (const c of ['G=git; $G commit -m x', 'C=commit; git $C -m x', '$(echo git) commit', 'git $(echo commit)', 'git `echo commit`', 'git ${C} -m x']) {
      assert.equal(bashEn(dir, c).status, 2, c);
    }
  });
});

test('expansion en comando o subcomando git se permite en rama de trabajo y sin falsos positivos en main', () => {
  conRepo('feat/88-x', (dir) => {
    for (const c of ['G=git; $G commit -m x', 'C=commit; git $C -m x', '$(echo git) commit', 'git $(echo commit)']) {
      assert.equal(bashEn(dir, c).status, 0, c);
    }
  });
  conRepo('main', (dir) => {
    for (const c of ['git status', 'git log --format=%H', 'git commit-tree -h', 'echo $HOME', 'git show $(git rev-parse HEAD)', 'git -C $PWD status']) {
      assert.equal(bashEn(dir, c).status, 0, c);
    }
  });
});
