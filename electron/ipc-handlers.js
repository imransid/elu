/**
 * EluInstnt — IPC Handler Registration
 * =======================================
 * Registers all Inter-Process Communication handlers
 * that the renderer (React) can invoke via window.electronAPI.
 *
 * Each handler is registered with ipcMain.handle() (for async invoke)
 * or ipcMain.on() (for one-way send).
 */

import { ipcMain, BrowserWindow, dialog, Notification, app } from 'electron';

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
  // NOTIFICATIONS
  // ==============================================
  ipcMain.on('show-notification', (_event, { title, body }) => {
    new Notification({ title, body }).show();
  });

  console.log('[EluInstnt] IPC handlers registered ✓');
}
