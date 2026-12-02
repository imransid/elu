/**
 * EluInstnt — Electron Main Process
 * ===================================
 * Entry point for the desktop app. Handles:
 * - Creating the main browser window
 * - Spawning the Python FastAPI backend as a child process
 * - IPC communication between renderer and main process
 * - App lifecycle (ready, close, quit)
 */

import { app, BrowserWindow, globalShortcut, shell } from 'electron';
import { spawn } from 'child_process';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { setupIpcHandlers } from './ipc-handlers.js';
import { registerFreezonerIpc } from './freezoner-ipc.js';

// __dirname equivalent for ES modules
const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

// ==============================================
// GLOBAL REFERENCES
// ==============================================
// Keep references so they don't get garbage collected
let mainWindow = null;
let pythonProcess = null;

// Determine if we're in development mode
const isDev = !app.isPackaged;


// ==============================================
// PYTHON BACKEND MANAGEMENT
// ==============================================

/**
 * Spawn the Python FastAPI backend as a child process.
 * In dev mode, runs from the backend/ directory.
 * In production, runs from the bundled app resources.
 */
function startPythonBackend() {
  // In dev mode, the backend is started by `concurrently` in the dev script.
  // Only spawn the Python process in production (packaged) builds.
  if (isDev) {
    console.log('[EluInstnt] Dev mode — backend managed by dev script, skipping spawn.');
    return;
  }

  const backendDir = path.join(process.resourcesPath, 'backend');

  // Conversation images (and other per-user data) live under userData so they
  // survive app updates and aren't bundled into the read-only app resources.
  // The Python backend reads ELU_USERDATA_DIR to locate the image store.
  const userDataDir = app.getPath('userData');
  try {
    fs.mkdirSync(userDataDir, { recursive: true });
  } catch (e) {
    console.warn('[EluInstnt] Could not ensure userData dir:', e.message);
  }

  console.log('[EluInstnt] Starting Python backend from:', backendDir);

  // Spawn uvicorn to run our FastAPI app
  pythonProcess = spawn('python3', [
    '-m', 'uvicorn',
    'main:app',
    '--host', '127.0.0.1',
    '--port', '8000',
    '--log-level', 'info'
  ], {
    cwd: backendDir,
    env: { ...process.env, ELU_USERDATA_DIR: userDataDir },  // pass through + image store location
    stdio: ['pipe', 'pipe', 'pipe']
  });

  // Log Python stdout
  pythonProcess.stdout.on('data', (data) => {
    const msg = data.toString().trim();
    if (msg) console.log(`[Python] ${msg}`);
  });

  // Log Python stderr (uvicorn logs go here)
  pythonProcess.stderr.on('data', (data) => {
    const msg = data.toString().trim();
    if (msg) console.log(`[Python] ${msg}`);
  });

  // Handle Python process exit
  pythonProcess.on('close', (code) => {
    console.log(`[EluInstnt] Python backend exited with code ${code}`);
    pythonProcess = null;
  });

  pythonProcess.on('error', (err) => {
    console.error('[EluInstnt] Failed to start Python backend:', err.message);
    pythonProcess = null;
  });
}

/**
 * Stop the Python backend gracefully.
 * Sends SIGTERM first, then SIGKILL after 5s if still alive.
 */
function stopPythonBackend() {
  if (!pythonProcess) return;

  console.log('[EluInstnt] Stopping Python backend...');
  pythonProcess.kill('SIGTERM');

  // Force kill after 5 seconds if still running
  const killTimer = setTimeout(() => {
    if (pythonProcess) {
      console.log('[EluInstnt] Force killing Python backend...');
      pythonProcess.kill('SIGKILL');
    }
  }, 5000);

  pythonProcess.on('close', () => {
    clearTimeout(killTimer);
  });
}


// ==============================================
// WINDOW CREATION
// ==============================================

/**
 * Create the main application window.
 * Uses a frameless design with custom title bar for that
 * modern Linear/Arc aesthetic.
 */
function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    title: 'EluInstnt',
    titleBarStyle: 'hiddenInset',   // macOS: hide title bar, keep traffic lights
    trafficLightPosition: { x: 16, y: 16 },
    backgroundColor: '#0a0a0f',     // Dark bg to avoid white flash
    show: false,                     // Don't show until ready (avoids flicker)
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,            // Security: isolate renderer from Node
      nodeIntegration: false,            // Security: no Node in renderer
      nodeIntegrationInSubFrames: false, // Security: no Node in iframes (FIMA preview)
      webSecurity: true,                 // keep same-origin policy on
      sandbox: false
    }
  });

  // --- Hardening for untrusted content (e.g. FIMA's AI-generated preview) ---
  // The preview renders in a sandboxed <iframe srcdoc> (allow-scripts only, no
  // allow-same-origin), but defend in depth at the window level too:
  //  * deny any attempt to open a new window
  //  * block navigation away from our own app (dev server / built index)
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    // Never open a new IN-APP window (defends the untrusted FIMA preview), but
    // send genuine external http/https links — the LinkedIn/Facebook OAuth
    // login and the developer-portal links — to the user's REAL browser. That
    // is where the login actually works: LinkedIn refuses embedded webviews,
    // and window.open is otherwise denied here, which is why the Connect button
    // appeared to do nothing.
    try {
      const u = new URL(url);
      if (u.protocol === 'http:' || u.protocol === 'https:') {
        shell.openExternal(url);
      }
    } catch {
      /* malformed url — ignore */
    }
    return { action: 'deny' };
  });
  mainWindow.webContents.on('will-navigate', (event, url) => {
    const allowed = isDev
      ? url.startsWith('http://localhost:5173')
      : url.startsWith('file://');
    if (!allowed) event.preventDefault();
  });

  // Load the app
  if (isDev) {
    // In development, load from Vite dev server
    mainWindow.loadURL('http://localhost:5173');
    // Open DevTools in dev mode (detached so it doesn't squish the app)
    mainWindow.webContents.openDevTools({ mode: 'detach' });
  } else {
    // In production, load the built HTML file
    mainWindow.loadFile(path.join(__dirname, '..', 'dist', 'index.html'));
  }

  // Show window when ready (smooth, no white flash)
  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
  });

  // Clean up reference when window is closed
  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}


// ==============================================
// KEYBOARD SHORTCUTS
// ==============================================

function registerShortcuts() {
  // Cmd+N — New Pipeline (sends message to renderer)
  globalShortcut.register('CommandOrControl+N', () => {
    if (mainWindow) {
      mainWindow.webContents.send('shortcut', 'new-pipeline');
    }
  });

  // Cmd+K — Search Leads
  globalShortcut.register('CommandOrControl+K', () => {
    if (mainWindow) {
      mainWindow.webContents.send('shortcut', 'search-leads');
    }
  });

  // Cmd+, — Open Settings
  globalShortcut.register('CommandOrControl+,', () => {
    if (mainWindow) {
      mainWindow.webContents.send('shortcut', 'open-settings');
    }
  });
}


// ==============================================
// APP LIFECYCLE
// ==============================================

app.whenReady().then(() => {
  console.log('[EluInstnt] App starting...');

  // 1. Start Python backend first
  startPythonBackend();

  // 2. Create the window
  createWindow();

  // 3. Register keyboard shortcuts
  registerShortcuts();

  // 4. Set up IPC handlers
  setupIpcHandlers();
  // 4b. FreeZoner Conversations: filesystem store + AI brain (main-process only)
  registerFreezonerIpc();

  // macOS: re-create window when dock icon is clicked
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

// Quit when all windows are closed (except macOS)
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

// Clean up before quitting
app.on('before-quit', () => {
  // Unregister all shortcuts
  globalShortcut.unregisterAll();
  // Stop Python backend
  stopPythonBackend();
});

// Handle uncaught exceptions gracefully
process.on('uncaughtException', (error) => {
  console.error('[EluInstnt] Uncaught exception:', error);
});
