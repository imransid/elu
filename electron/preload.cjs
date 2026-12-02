/**
 * EluInstnt — Electron Preload Script
 * =====================================
 * Runs before the renderer process loads.
 * Exposes a safe API bridge between the renderer (React)
 * and the main process (Node.js) via contextBridge.
 *
 * The renderer can access these via: window.electronAPI
 *
 * .cjs extension: package has "type": "module" — preload must load as
 * CommonJS (require) to match the bridge pattern below.
 */

const { contextBridge, ipcRenderer } = require('electron');

// ==============================================
// CONTEXT BRIDGE — Safe IPC API
// ==============================================
// Only expose specific, whitelisted functions.
// Never expose ipcRenderer directly (security risk).

contextBridge.exposeInMainWorld('electronAPI', {
  // --- App Info ---
  // Get basic app information
  getAppInfo: () => ipcRenderer.invoke('get-app-info'),

  // --- Backend Status ---
  // Check if the Python backend is running
  getBackendStatus: () => ipcRenderer.invoke('get-backend-status'),

  // --- Window Controls ---
  // Minimize, maximize, close the window
  minimizeWindow: () => ipcRenderer.send('window-minimize'),
  maximizeWindow: () => ipcRenderer.send('window-maximize'),
  closeWindow: () => ipcRenderer.send('window-close'),

  // --- Keyboard Shortcuts ---
  // Listen for keyboard shortcut events from main process
  onShortcut: (callback) => {
    ipcRenderer.on('shortcut', (_event, action) => callback(action));
    // Return cleanup function
    return () => {
      ipcRenderer.removeAllListeners('shortcut');
    };
  },

  // --- File System ---
  // Open file dialog (for importing leads, etc.)
  openFileDialog: (options) => ipcRenderer.invoke('open-file-dialog', options),

  // Open a local folder/file (e.g. a generated FIMA project) in Finder/Explorer
  revealPath: (targetPath) => ipcRenderer.invoke('reveal-path', targetPath),

  // Open an external http/https URL in the user's real browser (e.g. the
  // AutoPP LinkedIn/Facebook OAuth login). Returns { ok, error }.
  openExternal: (url) => ipcRenderer.invoke('open-external', url),

  // --- Notifications ---
  // Show native desktop notification
  showNotification: (title, body) =>
    ipcRenderer.send('show-notification', { title, body }),

  // --- FimaOP: run a generated React Native app on the iOS Simulator ---
  fimaopPreflight: () => ipcRenderer.invoke('fimaop-preflight'),
  fimaopRunIOS: (payload) => ipcRenderer.invoke('fimaop-run-ios', payload),
  fimaopStop: () => ipcRenderer.invoke('fimaop-stop'),
  // Stream build/run logs; returns an unsubscribe fn.
  onFimaopLog: (callback) => {
    const handler = (_event, msg) => callback(msg);
    ipcRenderer.on('fimaop-log', handler);
    return () => ipcRenderer.removeListener('fimaop-log', handler);
  },
});

// ==============================================
// FreeZoner Conversations — local-first store + AI brain
// ==============================================
// Filesystem storage and all AI calls run in the main process. The renderer
// uses ONLY this typed bridge (never Node, localStorage, or IndexedDB). API keys
// never cross this boundary: getSettings returns presence booleans, not values.
contextBridge.exposeInMainWorld('freezoner', {
  listConversations: () => ipcRenderer.invoke('freezoner:list'),
  getConversation: (id) => ipcRenderer.invoke('freezoner:get', id),
  saveConversation: (conv) => ipcRenderer.invoke('freezoner:save', conv),
  deleteConversation: (id) => ipcRenderer.invoke('freezoner:delete', id),
  saveImage: (convId, payload) => ipcRenderer.invoke('freezoner:saveImage', { convId, payload }),
  loadImage: (convId, imageId, ext) => ipcRenderer.invoke('freezoner:loadImage', { convId, imageId, ext }),
  generateGuidance: (req) => ipcRenderer.invoke('freezoner:generateGuidance', req),
  getSettings: () => ipcRenderer.invoke('freezoner:getSettings'),
  setSettings: (patch) => ipcRenderer.invoke('freezoner:setSettings', patch),
});
