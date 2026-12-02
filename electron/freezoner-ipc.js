/**
 * EluInstnt — FreeZoner Conversations: IPC surface (main process)
 * ==============================================================
 * Registers the ipcMain handlers the renderer reaches through `window.freezoner`
 * (see preload.cjs). Store operations return their value (and reject to the
 * renderer on error, which the UI catches). `generateGuidance` returns
 * { ok, guidance } | { ok:false, error } so a failed AI call never throws away
 * the user's already-saved message; the UI shows a retry instead.
 */

import { ipcMain } from 'electron';
import * as store from './freezoner-store.js';
import * as settings from './freezoner-settings.js';
import { generateGuidance } from './freezoner-ai.js';

export function registerFreezonerIpc() {
  ipcMain.handle('freezoner:list', () => store.listConversations());
  ipcMain.handle('freezoner:get', (_e, id) => store.getConversation(id));
  ipcMain.handle('freezoner:save', (_e, conv) => store.saveConversation(conv));
  ipcMain.handle('freezoner:delete', (_e, id) => store.deleteConversation(id));
  ipcMain.handle('freezoner:saveImage', (_e, { convId, payload }) => store.saveImage(convId, payload));
  ipcMain.handle('freezoner:loadImage', (_e, { convId, imageId, ext }) => store.loadImage(convId, imageId, ext));

  ipcMain.handle('freezoner:getSettings', () => settings.getSettings());
  ipcMain.handle('freezoner:setSettings', (_e, patch) => settings.setSettings(patch));

  ipcMain.handle('freezoner:generateGuidance', async (_e, req) => {
    try {
      const guidance = await generateGuidance(req || {});
      return { ok: true, guidance };
    } catch (e) {
      return { ok: false, error: String(e && e.message ? e.message : e) };
    }
  });

  console.log('[EluInstnt] FreeZoner conversations IPC registered ✓');
}
