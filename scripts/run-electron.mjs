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

let child = null;
let restarting = false;

function start() {
  child = spawn(electronPath, args, {
    cwd: projectRoot,
    stdio: 'inherit',
    env,
    windowsHide: false,
  });
  child.on('close', (code, signal) => {
    if (restarting) { restarting = false; start(); return; } // file-change restart
    if (code === null) {
      console.error(electronPath, 'exited with signal', signal);
      process.exit(1);
    }
    process.exit(code ?? 0);
  });
}

start();

// Dev convenience: the Electron MAIN process does not hot-reload like the Vite
// renderer, so new ipcMain handlers / preload changes need a full restart. Watch
// the electron/ entry files and restart the main process automatically on change.
import { watch } from 'node:fs';
let restartTimer = null;
for (const f of [
  'main.js',
  'ipc-handlers.js',
  'preload.cjs',
  'freezoner-ipc.js',
  'freezoner-store.js',
  'freezoner-settings.js',
  'freezoner-ai.js',
]) {
  const p = join(projectRoot, 'electron', f);
  if (!existsSync(p)) continue;
  try {
    watch(p, () => {
      clearTimeout(restartTimer);
      restartTimer = setTimeout(() => {
        if (child && !child.killed) {
          console.log('[run-electron] electron/ changed — restarting main process…');
          restarting = true;
          child.kill('SIGTERM');
        }
      }, 250);
    });
  } catch { /* watching is best-effort */ }
}

['SIGINT', 'SIGTERM'].forEach((sig) => {
  process.on(sig, () => {
    if (child && !child.killed) {
      child.kill(sig);
    }
  });
});
