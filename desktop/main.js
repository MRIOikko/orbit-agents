// Orbit Agents desktop shell: starts the Python backend, shows the station in its own window,
// and stops the backend when you close the app.
const { app, BrowserWindow, Menu, dialog, shell } = require("electron");
const { spawn } = require("child_process");
const net = require("net");
const path = require("path");

let backend = null;
let win = null;
let quitting = false;

const freePort = () =>
  new Promise((resolve) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });

async function waitForBackend(url, timeoutMs = 60000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (backend.spawnError) throw backend.spawnError;
    if (backend.exitCode !== null) throw new Error("The backend stopped while starting.");
    try {
      if ((await fetch(url)).ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error("The backend took too long to start.");
}

function startBackend(port, home) {
  const env = { ...process.env, ORBIT_PORT: String(port), ORBIT_HOME: home };
  // stdin stays open as a lifeline: the backend exits when it closes, even if this app crashes.
  const opts = { env, stdio: ["pipe", "ignore", "ignore"], windowsHide: true };
  if (app.isPackaged) {
    const exe = path.join(process.resourcesPath, "backend", process.platform === "win32" ? "orbit-backend.exe" : "orbit-backend");
    return spawn(exe, ["--app"], opts);
  }
  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  return spawn(python, [path.join(__dirname, "..", "launcher.py"), "--app"], { ...opts, cwd: path.join(__dirname, "..") });
}

function buildMenu(home) {
  const mac = process.platform === "darwin";
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      // On macOS the first menu is the app menu, and copy/paste shortcuts only work with an Edit menu.
      ...(mac ? [{ role: "appMenu" }, { role: "editMenu" }] : []),
      {
        label: "File",
        submenu: [
          { label: "Open Data Folder", click: () => shell.openPath(home) },
          { label: "Open Log", click: () => shell.openPath(path.join(home, "orbit.log")) },
          { type: "separator" },
          { role: "quit" },
        ],
      },
      { label: "View", submenu: [{ role: "reload" }, { role: "toggleDevTools" }, { type: "separator" }, { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" }, { role: "togglefullscreen" }] },
    ])
  );
}

async function start() {
  const home = path.join(app.getPath("documents"), "Orbit Agents");
  buildMenu(home);
  win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 900,
    minHeight: 600,
    title: "Orbit Agents",
    backgroundColor: "#070d0b",
    icon: path.join(__dirname, "build", "icon.png"),
    webPreferences: { contextIsolation: true, sandbox: true },
  });
  // Links (REU sites, applications) open in your normal browser, not inside the app.
  // Only web links; other schemes (file:, ms-msdt:, ...) could launch local programs.
  win.webContents.setWindowOpenHandler(({ url }) => {
    try {
      if (["http:", "https:"].includes(new URL(url).protocol)) shell.openExternal(url);
    } catch {}
    return { action: "deny" };
  });
  win.on("page-title-updated", (e) => e.preventDefault());
  win.loadFile(path.join(__dirname, "loading.html"));

  const port = await freePort();
  win.webContents.on("will-navigate", (e, url) => {
    if (!url.startsWith(`http://127.0.0.1:${port}/`)) e.preventDefault(); // the window only ever shows the station
  });
  backend = startBackend(port, home);
  backend.on("error", (e) => (backend.spawnError = e)); // e.g. exe missing or quarantined by antivirus
  backend.on("exit", () => {
    if (!quitting) app.quit(); // "Shut down" button, or a crash
  });
  try {
    await waitForBackend(`http://127.0.0.1:${port}/api/state`);
    await win.loadURL(`http://127.0.0.1:${port}/`);
  } catch (e) {
    dialog.showErrorBox("Orbit Agents could not start", `${e.message}\n\nDetails are in ${path.join(home, "orbit.log")}`);
    app.quit();
  }
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });
  app.whenReady().then(start);
  app.on("window-all-closed", () => app.quit());
  app.on("before-quit", () => {
    quitting = true;
    if (backend && backend.exitCode === null) backend.kill();
  });
}
