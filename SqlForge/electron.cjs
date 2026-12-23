const { app, BrowserWindow, dialog, session, shell } = require('electron');
const path = require('path');
const url = require('url');
const fs = require('fs');
const net = require('net');
const crypto = require('crypto');
const { spawn } = require('child_process');

const BACKEND_PORT = 8000;
const BACKEND_TIMEOUT_MS = 120000;
const DEV_SERVER_PORT = 5173;
// Shared with the backend so it can tell this app apart from a random web page.
const API_TOKEN = crypto.randomBytes(32).toString('hex');
const isDev = !app.isPackaged && process.argv.includes('--dev');
const devServerUrl = process.env.VITE_DEV_SERVER_URL || (isDev ? `http://localhost:${DEV_SERVER_PORT}` : null);

let backendProcess = null;
let mainWindow = null;

function isPortOpen(port, host) {
  return new Promise((resolve) => {
    const socket = net.connect({ port, host });
    const done = (open) => {
      socket.destroy();
      resolve(open);
    };
    socket.once('connect', () => done(true));
    socket.once('error', () => done(false));
  });
}

// Readiness is detected by connecting to the port: log output is not a reliable
// signal (uvicorn writes its startup message to stderr).
async function waitForPort(port, host, isAlive = () => true) {
  const deadline = Date.now() + BACKEND_TIMEOUT_MS;
  while (Date.now() < deadline && isAlive()) {
    if (await isPortOpen(port, host)) return true;
    await new Promise((resolve) => setTimeout(resolve, 300));
  }
  return false;
}

function fail(message) {
  console.error(`[Backend] ${message}`);
  dialog.showErrorBox('Backend Error', message);
  app.quit();
}

function backendCommand() {
  if (app.isPackaged) {
    const name = process.platform === 'win32' ? 'sqlforge-backend.exe' : 'sqlforge-backend';
    const command = path.join(process.resourcesPath, 'bin', name);
    return { command, args: [], cwd: path.dirname(command) };
  }
  // Run uvicorn directly (no shell, no --reload) so that quitting really stops it.
  const cwd = path.join(__dirname, '..', 'SqlForge-Backend');
  const venvPython = process.platform === 'win32'
    ? path.join(cwd, 'venv', 'Scripts', 'python.exe')
    : path.join(cwd, 'venv', 'bin', 'python');
  const command = fs.existsSync(venvPython) ? venvPython : (process.platform === 'win32' ? 'python' : 'python3');
  return { command, args: ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(BACKEND_PORT)], cwd };
}

async function startBackend() {
  if (await isPortOpen(BACKEND_PORT, '127.0.0.1')) {
    // In development a backend started by hand is fine to reuse.
    if (!app.isPackaged) return true;
    fail(`Port ${BACKEND_PORT} is already in use. Close the other program and start SqlForge again.`);
    return false;
  }

  const { command, args, cwd } = backendCommand();
  if (app.isPackaged && !fs.existsSync(command)) {
    fail(`Backend executable not found at: ${command}\nPlease ensure the application was packaged correctly.`);
    return false;
  }

  console.log(`[Backend] Starting backend process: ${command} ${args.join(' ')}`);
  let alive = true;
  backendProcess = spawn(command, args, {
    cwd,
    env: { ...process.env, PYTHONPATH: '.', SQLFORGE_TOKEN: API_TOKEN },
  });
  backendProcess.stdout.on('data', (data) => console.log(`[Backend STDOUT]: ${data}`));
  backendProcess.stderr.on('data', (data) => console.error(`[Backend STDERR]: ${data}`));
  backendProcess.on('close', (code) => {
    alive = false;
    console.log(`[Backend] Process exited with code ${code}`);
  });
  backendProcess.on('error', (err) => {
    alive = false;
    console.error('[Backend] Error with backend process:', err);
  });

  if (await waitForPort(BACKEND_PORT, '127.0.0.1', () => alive)) return true;
  fail('The backend did not start. Check the terminal output for details.');
  return false;
}

function stopBackend() {
  if (backendProcess) {
    console.log('[Backend] Stopping backend process...');
    backendProcess.kill('SIGINT');
    backendProcess = null;
  }
}

function injectApiToken() {
  const filter = { urls: [`http://localhost:${BACKEND_PORT}/*`, `http://127.0.0.1:${BACKEND_PORT}/*`] };
  session.defaultSession.webRequest.onBeforeSendHeaders(filter, (details, callback) => {
    const requestHeaders = { ...details.requestHeaders };
    // Only the app window gets the token, never popups such as Grafana.
    if (mainWindow && !mainWindow.isDestroyed() && details.webContentsId === mainWindow.webContents.id) {
      requestHeaders['X-SqlForge-Token'] = API_TOKEN;
    }
    callback({ requestHeaders });
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1200,
    height: 800,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
    },
  });

  // External links open in the system browser; backend downloads stay in the app.
  mainWindow.webContents.setWindowOpenHandler(({ url: target }) => {
    if (target.startsWith(`http://localhost:${BACKEND_PORT}/`)) return { action: 'allow' };
    if (/^https?:\/\//.test(target)) shell.openExternal(target);
    return { action: 'deny' };
  });

  const startUrl = devServerUrl
    || url.format({
      pathname: path.join(__dirname, 'dist', 'index.html'),
      protocol: 'file:',
      slashes: true,
    });

  mainWindow.loadURL(startUrl);

  // Open the DevTools.
  // mainWindow.webContents.openDevTools();
}

app.on('will-quit', stopBackend);

app.whenReady().then(async () => {
  injectApiToken();
  if (!(await startBackend())) return;
  if (isDev && !(await waitForPort(DEV_SERVER_PORT, 'localhost'))) {
    fail('The Vite dev server did not start.');
    return;
  }
  console.log('[Backend] Backend is ready, creating window.');
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
