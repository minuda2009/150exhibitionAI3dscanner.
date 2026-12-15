/*
 * electron/preload.js
 *
 * What it does:
 *   Safe contextBridge preload script connecting the Operator UI to Electron's
 *   main process for PIN-protected kiosk exit, startup checklist checks, and
 *   reopening the Visitor window if needed.
 *
 * How to run:
 *   Loaded automatically by electron/main.js when opening kiosk windows.
 */

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kioskBridge", {
  isElectron: true,
  verifyAndExit: (pin) => ipcRenderer.invoke("kiosk:verify-exit", pin),
  getStartupChecklist: () => ipcRenderer.invoke("kiosk:checklist"),
  reopenVisitorWindow: () => ipcRenderer.invoke("kiosk:reopen-visitor"),
  onPromptExitPin: (callback) => {
    ipcRenderer.on("kiosk:prompt-pin", () => callback());
  },
});
