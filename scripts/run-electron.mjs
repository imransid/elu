/**
 * Spawns the Electron app with a sanitized environment.
 * Cursor (and other VS Code–based IDEs) often inject ELECTRON_RUN_AS_NODE=1
 * and NODE_OPTIONS=--inspect* in integrated terminals, which makes the
 * real Electron binary misbehave and can crash with SIGTRAP/EXC_BREAKPOINT.
 * @see https://forum.cursor.com/t/scripts-run-in-terminal-fail/144913
 *
 * When the launcher is `yarn node`, the parent also sets NODE_OPTIONS with
 * --experimental-loader and Yarn's PnP loader. Forwarding that to the Electron
 * process can crash the embedded Node (SIGTRAP). The child only needs the
 * -r .pnp.cjs hook, not the ESM loader, for this app.
 */

import { existsSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { join, dirname } from 'node:path';
import process from 'node:process';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const projectRoot = join(dirname(fileURLToPath(import.meta.url)), '..');
const pnpCjs = join(projectRoot, '.pnp.cjs');
const electronPath = require('electron');

function buildChildNodeOptions() {
  // Do not forward the parent's NODE_OPTIONS (Yarn PnP injects
  // --experimental-loader …/.pnp.loader.mjs, which is unsafe for Electron).
  // CJS PnP hook is enough for this main process; see Yarn + Electron notes.
  if (existsSync(pnpCjs)) {
    return `-r ${pnpCjs}`;
  }
  return '';
}

const args = process.argv.length > 2 ? process.argv.slice(2) : ['.'];

const env = { ...process.env };
delete env.ELECTRON_RUN_AS_NODE;

const next = buildChildNodeOptions();
if (next) {
  env.NODE_OPTIONS = next;
} else {
  delete env.NODE_OPTIONS;
}

const child = spawn(electronPath, args, {
  cwd: projectRoot,
  stdio: 'inherit',
  env,
  windowsHide: false,
});

child.on('close', (code, signal) => {
  if (code === null) {
    console.error(electronPath, 'exited with signal', signal);
    process.exit(1);
  }
  process.exit(code ?? 0);
});

['SIGINT', 'SIGTERM'].forEach((sig) => {
  process.on(sig, () => {
    if (!child.killed) {
      child.kill(sig);
    }
  });
});
