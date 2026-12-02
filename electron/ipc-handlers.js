/**
 * EluInstnt — IPC Handler Registration
 * =======================================
 * Registers all Inter-Process Communication handlers
 * that the renderer (React) can invoke via window.electronAPI.
 *
 * Each handler is registered with ipcMain.handle() (for async invoke)
 * or ipcMain.on() (for one-way send).
 */

import { ipcMain, BrowserWindow, dialog, Notification, app, shell } from 'electron';
import { spawn } from 'child_process';
import { promises as fsp } from 'fs';
import os from 'os';
import path from 'path';

// The currently running FimaOP simulator process (so Stop can kill it).
let fimaopRunner = null;

async function writeProjectFiles(dir, files) {
  for (const [rel, content] of Object.entries(files || {})) {
    const p = path.join(dir, rel);
    await fsp.mkdir(path.dirname(p), { recursive: true });
    await fsp.writeFile(p, content);
  }
}

/**
 * Register all IPC handlers.
 * Called once during app startup in main.js.
 */
export function setupIpcHandlers() {
  // ==============================================
  // APP INFO
  // ==============================================
  ipcMain.handle('get-app-info', () => {
    return {
      name: 'EluInstnt',
      version: app.getVersion(),
      platform: process.platform,
      arch: process.arch,
    };
  });

  // ==============================================
  // BACKEND STATUS
  // ==============================================
  ipcMain.handle('get-backend-status', async () => {
    try {
      // Try to hit the health endpoint
      const response = await fetch('http://127.0.0.1:8000/health');
      if (response.ok) {
        return { status: 'running', data: await response.json() };
      }
      return { status: 'error', message: 'Backend returned non-OK status' };
    } catch {
      return { status: 'starting', message: 'Backend not ready yet' };
    }
  });

  // ==============================================
  // WINDOW CONTROLS
  // ==============================================
  ipcMain.on('window-minimize', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win) win.minimize();
  });

  ipcMain.on('window-maximize', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win) {
      if (win.isMaximized()) {
        win.unmaximize();
      } else {
        win.maximize();
      }
    }
  });

  ipcMain.on('window-close', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win) win.close();
  });

  // ==============================================
  // FILE DIALOG
  // ==============================================
  ipcMain.handle('open-file-dialog', async (_event, options) => {
    const result = await dialog.showOpenDialog({
      properties: ['openFile'],
      filters: options?.filters || [{ name: 'All Files', extensions: ['*'] }],
      ...options,
    });
    return result;
  });

  // ==============================================
  // REVEAL A LOCAL PATH (open a generated FIMA project folder)
  // ==============================================
  ipcMain.handle('reveal-path', async (_event, targetPath) => {
    if (!targetPath || typeof targetPath !== 'string') {
      return { ok: false, error: 'No path provided' };
    }
    // openPath opens the folder itself (or default app for a file); fall back to
    // revealing it in the file manager if that fails.
    const err = await shell.openPath(targetPath);
    if (err) {
      shell.showItemInFolder(targetPath);
    }
    return { ok: !err, error: err || null };
  });

  // ==============================================
  // OPEN AN EXTERNAL URL IN THE SYSTEM BROWSER
  // ==============================================
  // Used by the AutoPP "Connect" flow: LinkedIn/Facebook OAuth login must run in
  // the user's REAL browser (LinkedIn refuses embedded webviews). Calling this
  // directly is more reliable than relying on window.open being intercepted by
  // setWindowOpenHandler — that path silently no-ops if interception changes.
  // Only http/https is allowed, so a malicious link can't launch a local app or
  // a file:// path through this channel.
  ipcMain.handle('open-external', async (_event, url) => {
    if (!url || typeof url !== 'string') {
      return { ok: false, error: 'No URL provided' };
    }
    try {
      const u = new URL(url);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') {
        return { ok: false, error: `Blocked non-web URL (${u.protocol})` };
      }
      await shell.openExternal(url);
      return { ok: true };
    } catch (e) {
      return { ok: false, error: String(e && e.message ? e.message : e) };
    }
  });

  // ==============================================
  // NOTIFICATIONS
  // ==============================================
  ipcMain.on('show-notification', (_event, { title, body }) => {
    new Notification({ title, body }).show();
  });

  // ==============================================
  // FimaOP — RUN A GENERATED REACT NATIVE APP ON THE iOS SIMULATOR
  // ==============================================
  // Preflight: is the toolchain present? (iOS Simulator is macOS + Xcode only.)
  ipcMain.handle('fimaop-preflight', async () => {
    if (process.platform !== 'darwin') {
      return { ok: false, platform: process.platform, checks: {}, missing: ['macOS + Xcode (the iOS Simulator is macOS-only)'] };
    }
    const probes = { node: 'node -v', npx: 'npx -v', xcode: 'xcodebuild -version', pod: 'pod --version', watchman: 'watchman --version' };
    const checks = {}; const missing = [];
    for (const [k, cmd] of Object.entries(probes)) {
      const ok = await new Promise((res) => {
        const c = spawn('bash', ['-lc', cmd]); c.on('error', () => res(false)); c.on('close', (code) => res(code === 0));
      });
      checks[k] = ok;
      if (!ok && k !== 'watchman') missing.push(k); // watchman is optional
    }
    return { ok: missing.length === 0, platform: 'darwin', checks, missing };
  });

  // Run: write the generated project, scaffold a native RN project, overlay our
  // screens, install deps + pods, and launch on the iOS Simulator — streaming logs.
  ipcMain.handle('fimaop-run-ios', async (event, { files, appName } = {}) => {
    if (process.platform !== 'darwin') return { ok: false, error: 'Running on the iOS Simulator requires macOS + Xcode.' };
    if (fimaopRunner) return { ok: false, error: 'A run is already in progress — Stop it first.' };
    const send = (level, line) => { try { event.sender.send('fimaop-log', { level, line: String(line) }); } catch (e) { /* window gone */ } };
    try {
      const safe = (appName || 'FimaOpApp').replace(/[^A-Za-z0-9]/g, '') || 'FimaOpApp';
      const base = path.join(os.tmpdir(), 'fimaop-rn');
      const genDir = path.join(base, '_gen');
      const appDir = path.join(base, safe);
      await fsp.rm(base, { recursive: true, force: true });
      await fsp.mkdir(genDir, { recursive: true });
      await writeProjectFiles(genDir, files);
      send('info', `[runner v2 · npm + isolated env] Wrote ${Object.keys(files || {}).length} files. Scaffolding a native React Native project with npm (first run downloads the template + pods — a few minutes)…`);

      const q = (s) => JSON.stringify(s);
      const script = [
        'set -o pipefail',
        `cd ${q(base)}`,
        // 1) full native project (creates ios/ + android/). Use npm (plain
        // node_modules — RN autolinking needs it, not Yarn Berry/PnP).
        // --install-pods=false: do NOT let init install pods via Bundler (it fails
        // on system Ruby without the `bundler` gem). We run plain `pod install`
        // ourselves below, which only needs the global CocoaPods (`pod`).
        `npx --yes @react-native-community/cli@latest init ${safe} --skip-git-init --pm npm --install-pods=false`,
        // 2) overlay our faithful screens over the template app
        `rm -f ${q(path.join(appDir, 'App.tsx'))} ${q(path.join(appDir, 'App.jsx'))}`,
        `cp -R ${q(path.join(genDir, 'src'))} ${q(appDir + '/')}`,
        `cp ${q(path.join(genDir, 'App.jsx'))} ${q(path.join(appDir, 'App.jsx'))}`,
        `cd ${q(appDir)}`,
        // 3) runtime deps used by the generated screens (SvgXml renderer)
        `npm install @react-navigation/native @react-navigation/native-stack react-native-safe-area-context react-native-screens react-native-svg`,
        // 4) iOS pods + launch on the simulator
        `(cd ios && pod install)`,
        `npx react-native run-ios`,
      ].join(' && \\\n');

      // CRITICAL: run with a CLEAN environment. The Electron parent carries this
      // repo's Yarn Berry / PnP setup (NODE_OPTIONS=-r .pnp.cjs, YARN_*/npm_*/
      // PROJECT_CWD) which would hijack node/npx resolution inside the generated RN
      // app and break Podfile autolinking. Strip all of it so the temp project uses
      // its own node_modules.
      const cleanEnv = { ...process.env };
      delete cleanEnv.NODE_OPTIONS;
      delete cleanEnv.PROJECT_CWD;
      delete cleanEnv.INIT_CWD;
      delete cleanEnv.COREPACK_ROOT;
      for (const k of Object.keys(cleanEnv)) {
        if (/^(npm_|YARN_|BERRY_)/.test(k)) delete cleanEnv[k];
      }

      // detached so we can kill the whole process group (metro + run-ios) on Stop.
      // stdin is a pipe so we can answer EVERY interactive prompt with "y" ("set all
      // Y") — a steady feed satisfies whichever command is waiting for input.
      fimaopRunner = spawn('bash', ['-lc', script], {
        detached: true,
        stdio: ['pipe', 'pipe', 'pipe'],
        env: cleanEnv,
      });
      const yesTimer = setInterval(() => {
        try { if (fimaopRunner && fimaopRunner.stdin && fimaopRunner.stdin.writable) fimaopRunner.stdin.write('y\n'); } catch (e) { /* pipe closed */ }
      }, 800);
      const stopYes = () => { clearInterval(yesTimer); try { fimaopRunner && fimaopRunner.stdin && fimaopRunner.stdin.end(); } catch (e) { /* ignore */ } };
      fimaopRunner.stdout.on('data', (d) => send('log', d));
      fimaopRunner.stderr.on('data', (d) => send('log', d));
      fimaopRunner.on('close', (code) => { stopYes(); send(code === 0 ? 'done' : 'error', `Process exited with code ${code}.`); fimaopRunner = null; });
      fimaopRunner.on('error', (e) => { stopYes(); send('error', `Failed to start: ${e}`); fimaopRunner = null; });
      return { ok: true, appDir };
    } catch (e) {
      send('error', String(e && e.message ? e.message : e));
      fimaopRunner = null;
      return { ok: false, error: String(e && e.message ? e.message : e) };
    }
  });

  ipcMain.handle('fimaop-stop', async () => {
    if (!fimaopRunner) return { ok: false, error: 'Nothing is running.' };
    try { process.kill(-fimaopRunner.pid, 'SIGTERM'); } catch (e) { try { fimaopRunner.kill('SIGTERM'); } catch (_) { /* ignore */ } }
    fimaopRunner = null;
    return { ok: true };
  });

  console.log('[EluInstnt] IPC handlers registered ✓ (incl. FimaOP iOS-run: preflight/run-ios/stop)');
}
