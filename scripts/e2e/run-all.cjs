// Run all browser suites against the production build, using the project's pinned Playwright (devDependency).
//   npm run test:e2e          (builds first, then runs this script)
// Starts `vite preview` on PREVIEW_PORT (default 4199), runs the four read-only suites, stops the server.
// Needs the Chromium build for playwright@1.62.1 (`npx playwright install chromium` once per machine).
const { spawn } = require('child_process');
const path = require('path');
const http = require('http');

const ROOT = path.resolve(__dirname, '..', '..');
const PORT = Number(process.env.PREVIEW_PORT || 4199);
const ORIGIN = `http://localhost:${PORT}`;
const env = { ...process.env, PREVIEW_ORIGIN: ORIGIN };
delete env.PLAYWRIGHT_MODULE; // always the pinned local module, never an incidental cache

const suites = [
  ['demo-readiness.cjs', {}],
  ['reveal-flow.cjs', {}],
  ['citation-flow.cjs', { BASE_URL: `${ORIGIN}/?e2e` }],
  ['credibility-flow.cjs', { BASE_URL: `${ORIGIN}/?e2e` }],
];

function waitForServer(deadline) {
  return new Promise((resolve, reject) => {
    const tryOnce = () => {
      http.get(ORIGIN, (res) => { res.resume(); resolve(); }).on('error', () => {
        if (Date.now() > deadline) reject(new Error(`preview server did not start on ${ORIGIN}`));
        else setTimeout(tryOnce, 250);
      });
    };
    tryOnce();
  });
}

function run(cmd, args, extraEnv) {
  return new Promise((resolve) => {
    const p = spawn(cmd, args, { cwd: ROOT, env: { ...env, ...extraEnv }, stdio: 'inherit' });
    p.on('exit', (code) => resolve(code ?? 1));
  });
}

(async () => {
  console.log(`playwright ${require('playwright/package.json').version} (local devDependency)`);
  const server = spawn(path.join(ROOT, 'node_modules', '.bin', 'vite'), ['preview', '--port', String(PORT), '--strictPort'], { cwd: ROOT, stdio: 'ignore' });
  const results = [];
  try {
    await waitForServer(Date.now() + 20000);
    for (const [file, extra] of suites) {
      console.log(`\n=== ${file}`);
      results.push([file, await run(process.execPath, [path.join(__dirname, file)], extra)]);
    }
  } finally {
    server.kill('SIGTERM');
  }
  console.log('\n' + results.map(([f, c]) => `${c === 0 ? 'PASS' : 'FAIL'}  ${f}`).join('\n'));
  process.exit(results.length === suites.length && results.every(([, c]) => c === 0) ? 0 : 1);
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
