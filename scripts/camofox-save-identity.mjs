// Run ONCE per agent, on the OLD image (camofox-browser 1.19.0, camoucore 0.8.x), before upgrading.
//
// browser-fingerprint.json is the launcher's input. Fonts, voices, media devices, cores and more are
// drawn from it at every launch, and the new launcher draws them differently. This computes what the
// old launcher presents and saves it beside the fingerprint, where the upgraded camofox-browser reads
// it (release/camofox-browser/stable-fingerprint.patch). It starts no browser and touches no cookies.
//
// The old image does not have this file, so pipe it in, as the agent's own user:
//   host-root profile <name> -- sh -c 'cd /opt/camofox-browser && node --input-type=module -' \
//     < scripts/camofox-save-identity.mjs
//
// It prints names of what was saved and never the contents of any file.
import { spawn, spawnSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const fail = (message) => {
  console.error(`camofox-save-identity: ${message}`);
  process.exit(1);
};

if (process.getuid?.() === 0) fail('run as the agent user (uid 1000), not root');

const env = process.env;
const home = env.HERMES_HOME || '/opt/data';
const state = env.CAMOFOX_STATE_DIR || path.join(home, 'camofox-browser');
const file = env.CAMOFOX_FINGERPRINT_FILE || path.join(state, 'browser-fingerprint.json');
const target = `${file.replace(/\.json$/, '')}.resolved.json`;
const serverDir = env.CAMOFOX_SERVER_DIR || '/opt/camofox-browser';
const require = createRequire(path.join(serverDir, 'package.json'));

const packageDir = (name) => path.join(serverDir, 'node_modules', name);
const version = JSON.parse(fs.readFileSync(path.join(packageDir('camoucore'), 'package.json'), 'utf8')).version;
if (!version.startsWith('0.8.')) {
  fail(`this is camoucore ${version}, not the old 0.8 launcher; saving its values would not keep the old identity`);
}

let raw;
try {
  raw = fs.readFileSync(file, 'utf8');
} catch (err) {
  if (err.code === 'ENOENT') {
    console.log('camofox-save-identity: no fingerprint file here; nothing to keep');
    process.exit(0);
  }
  fail(`cannot read ${file} (${err.code})`);
}
let fingerprint;
try {
  fingerprint = JSON.parse(raw);
} catch {
  fail(`${file} is not JSON; left as it is`);
}

const backup = `${file}.pre-upgrade`;
try {
  fs.copyFileSync(file, backup, fs.constants.COPYFILE_EXCL);
  fs.chmodSync(backup, 0o600);
} catch (err) {
  if (err.code !== 'EEXIST') fail(`cannot back up ${file} (${err.code})`);
}

// The live service opens the browser on the Bot Desktop, whose size bounds the screen and window. The
// old launcher needs a display, so it gets a private one of that size: a stopped Bot Desktop has none,
// and a running one is a person's screen.
function configuredSize() {
  const size = env.HERMES_BD_GEOMETRY || '1440x900';
  if (!/^\d+x\d+$/.test(size)) fail('HERMES_BD_GEOMETRY is not <width>x<height>');
  return size;
}

function liveSize() {
  let desktop;
  try {
    desktop = fs.readFileSync(path.join(home, 'bot-desktop', 'env'), 'utf8');
  } catch {
    return undefined;
  }
  const published = {};
  for (const key of ['DISPLAY', 'XAUTHORITY']) {
    const value = new RegExp(`^${key}=(.*)$`, 'm').exec(desktop)?.[1];
    if (value) published[key] = value;
  }
  if (!published.DISPLAY) return undefined;
  const info = spawnSync('xdpyinfo', [], { env: { ...env, ...published }, encoding: 'utf8', timeout: 10000 });
  return /dimensions:\s+(\d+x\d+) /.exec(info.stdout || '')?.[1];
}

async function privateDisplay(size, dir) {
  const server = spawn('Xvnc', ['-displayfd', '3', '-geometry', size, '-depth', '24', '-dpi', '96', '-rfbport', '-1',
    '-rfbunixpath', path.join(dir, 'rfb.sock'), '-SecurityTypes', 'None', '-nolisten', 'tcp'],
  { stdio: ['ignore', 'ignore', 'ignore', 'pipe'] });
  process.on('exit', () => server.kill('SIGKILL'));
  const number = await new Promise((resolve) => {
    let seen = '';
    const done = (value) => { clearTimeout(timer); resolve(value); };
    const timer = setTimeout(() => done(undefined), 15000);
    server.on('error', () => done(undefined));
    server.on('exit', () => done(undefined));
    server.stdio[3].on('data', (chunk) => {
      seen += chunk;
      if (seen.includes('\n')) done(seen.trim());
    });
  });
  if (!number) fail('could not start a private X display (Xvnc)');
  server.unref();
  server.stdio[3].destroy();
  return `:${number}`;
}

// As service-run exports it.
function locale() {
  if (env.CAMOFOX_LOCALE) return env.CAMOFOX_LOCALE;
  const derived = (env.LC_ALL || env.LANG || '').split('.')[0].split('@')[0].replaceAll('_', '-');
  return derived && derived !== 'C' && derived !== 'POSIX' ? derived : 'en-US';
}

// The launcher writes a fontconfig cache under HOME; keep that out of the service's state.
const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'camofox-identity-'));
process.on('exit', () => fs.rmSync(scratch, { recursive: true, force: true }));
env.HOME = scratch;
env.CAMOUCAT_TELEMETRY = '0';
env.CAMOUFOX_FPGEN_DATA ||= path.join(serverDir, 'fpgen');

const size = liveSize() || configuredSize();
env.DISPLAY = await privateDisplay(size, scratch);
delete env.XAUTHORITY;
let config;
try {
  const { launchOptions } = await import(pathToFileURL(require.resolve('camoucat')));
  const options = await launchOptions({
    executable_path: env.CAMOUFOX_EXECUTABLE || '/opt/camoufox/camoucat-bin',
    headless: false,
    os: env.CAMOFOX_OS || 'linux',
    fingerprint,
    i_know_what_im_doing: true,
    humanize: true,
    enable_cache: true,
    geoip: false,
    locale: locale(),
    exclude_addons: ['UBO'],
  });
  config = JSON.parse(Object.keys(options.env)
    .filter((key) => /^CAMOU_CONFIG_\d+$/.test(key))
    .sort((a, b) => Number(a.split('_').pop()) - Number(b.split('_').pop()))
    .map((key) => options.env[key])
    .join(''));
} catch (err) {
  // The message can quote the fingerprint, so only its kind is printed.
  fail(`the old launcher failed (${err.name})`);
}

const PINNED = /^(fonts|voices|voices:speechd|navigator\.hardwareConcurrency|cpu:(arch|manufacturer))$|^(mediaDevices|screen|window|webGl|webGl2):/;
const pinned = Object.fromEntries(Object.entries(config)
  .filter(([key]) => PINNED.test(key) || /^(screen|window)\./.test(key)));
// The old launcher leaves the ratio to the display (1) unless it set one.
pinned['window.devicePixelRatio'] ??= 1;
// The old browser also answers to a font's metric twin; the new one only when it is listed.
for (const [twin, alias] of [['Carlito', 'Calibri'], ['Caladea', 'Cambria']]) {
  if (pinned.fonts?.includes(twin) && !pinned.fonts.includes(alias)) pinned.fonts.push(alias);
}
for (const key of ['fonts', 'navigator.hardwareConcurrency', 'screen.width', 'window.outerWidth']) {
  if (!pinned[key]) fail(`the old launcher gave no ${key}; nothing saved`);
}

const saved = {
  version: 1,
  fingerprint: crypto.createHash('sha256').update(JSON.stringify(fingerprint)).digest('hex'),
  config: pinned,
};
const tmp = `${target}.tmp-${process.pid}`;
try {
  fs.writeFileSync(tmp, JSON.stringify(saved), { mode: 0o600, flag: 'wx' });
  fs.renameSync(tmp, target);
} catch (err) {
  fs.rmSync(tmp, { force: true });
  fail(`cannot write ${target} (${err.code})`);
}
const groups = [...new Set(Object.keys(pinned).map((key) => key.split(/[.:]/)[0]))].sort();
console.log(`camofox-save-identity: saved ${groups.join(', ')} for a ${size} screen to ${target}`);
process.exit(0);
