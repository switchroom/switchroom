#!/usr/bin/env node
// Does a saved browser identity still look the same to a site? (HF-1023)
//
// release/camofox-browser/identity-fixture holds a SYNTHETIC fingerprint, the values the old stack
// (camofox-browser 1.19.0, camoucore 0.8.3, beta.48) resolved from it, and what a page saw in that
// browser. This launches the installed stack with those saved values and fails on any pinned signal
// that differs, so a launcher or browser bump that would sign agents out shows up in the image smoke.
// It also reads back drawn pixels (2D and WebGL), which must be what was drawn: a launcher that covers
// the canvas returns random data. Not compared: user agent and build (they follow the engine).
//
// Needs an X display (1440x900). `--record` writes expected.json from the installed stack instead.
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const args = process.argv.slice(2);
const record = args.includes('--record');
const fixture = args.find((a) => !a.startsWith('--'));
if (!fixture) throw new Error('usage: camofox-identity-check.mjs <fixture dir> [--record]');
const serverDir = process.env.CAMOFOX_SERVER_DIR || '/opt/camofox-browser';
const require = createRequire(path.join(serverDir, 'package.json'));
const load = async (name) => {
  const module = await import(pathToFileURL(require.resolve(name)));
  return module.default ?? module;
};

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'camofox-identity-check-'));
process.on('exit', () => fs.rmSync(tmp, { recursive: true, force: true }));
process.env.HOME = tmp;
process.env.CAMOUCAT_TELEMETRY = '0';

const read = (name) => fs.readFileSync(path.join(fixture, name));
const file = path.join(tmp, 'browser-fingerprint.json');
fs.writeFileSync(file, read('fingerprint.json'));
fs.copyFileSync(path.join(fixture, 'resolved.json'), path.join(tmp, 'browser-fingerprint.resolved.json'));
const fingerprint = JSON.parse(fs.readFileSync(file, 'utf8'));
const saved = JSON.parse(read('resolved.json'));
// Every saved family, and some that were not listed, so a font that appears also counts.
const candidates = [...new Set([...saved.config.fonts, 'Arial', 'Helvetica', 'Times New Roman', 'Courier New',
  'DejaVu Sans', 'Liberation Sans', 'Noto Sans', 'Ubuntu', 'Cantarell', 'Carlito', 'Calibri', 'Caladea', 'Cambria',
  'Segoe UI', 'Menlo', 'Verdana', 'Georgia', 'Tahoma'])].sort();

const probe = async (cands) => {
  const hash = async (value) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',
    new TextEncoder().encode(JSON.stringify(value))))).slice(0, 8).map((x) => x.toString(16).padStart(2, '0')).join('');
  const r = {};
  for (const k of ['platform', 'oscpu', 'language', 'hardwareConcurrency', 'maxTouchPoints', 'webdriver']) r[`navigator.${k}`] = navigator[k] ?? null;
  r['navigator.languages'] = navigator.languages.join();
  r.timezone = `${Intl.DateTimeFormat().resolvedOptions().timeZone} ${new Date(2027, 0, 1).getTimezoneOffset()}`;
  for (const k of ['width', 'height', 'availWidth', 'availHeight', 'availLeft', 'availTop', 'colorDepth', 'pixelDepth']) r[`screen.${k}`] = screen[k];
  for (const k of ['innerWidth', 'innerHeight', 'outerWidth', 'outerHeight', 'screenX', 'screenY', 'devicePixelRatio']) r[`window.${k}`] = window[k];
  const context = document.createElement('canvas').getContext('2d');
  const width = (font) => { context.font = `72px ${font}`; return context.measureText('mmmmmmmmmmlli').width; };
  const generic = ['monospace', 'serif', 'sans-serif'];
  r.fonts = cands.filter((f) => generic.some((g) => width(`"${f}", ${g}`) !== width(g)));
  // Text widths per family. CJK families are left out: beta.54 ships more CJK font files.
  r.fontWidths = await hash(r.fonts.filter((f) => !/CJK/.test(f)).map((f) => width(`"${f}", serif`)));
  for (let i = 0; i < 30 && !speechSynthesis.getVoices().length; i += 1) await new Promise((z) => setTimeout(z, 100));
  const voices = speechSynthesis.getVoices();
  r.voices = `${voices.length} ${await hash(voices.map((v) => [v.name, v.lang, v.voiceURI, v.default, v.localService]))}`;
  const devices = async () => (await navigator.mediaDevices.enumerateDevices()).map((d) => `${d.kind}|${d.label}`);
  r.mediaDevicesBeforeGrant = await devices();
  for (const kind of ['audio', 'video']) {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ [kind]: true });
      r[`media.${kind}`] = [stream.getTracks()[0].label, ...await devices()];
      stream.getTracks().forEach((t) => t.stop());
    } catch (error) { r[`media.${kind}`] = error.name; }
  }
  for (const type of ['webgl', 'webgl2']) {
    const gl = document.createElement('canvas').getContext(type);
    if (!gl) { r[type] = null; continue; }
    const debug = gl.getExtension('WEBGL_debug_renderer_info');
    r[`${type}.vendor`] = gl.getParameter(debug ? debug.UNMASKED_VENDOR_WEBGL : gl.VENDOR);
    r[`${type}.renderer`] = gl.getParameter(debug ? debug.UNMASKED_RENDERER_WEBGL : gl.RENDERER);
    r[`${type}.extensions`] = await hash(gl.getSupportedExtensions().sort());
  }
  // Pixel readback, checked against what was drawn rather than recorded.
  const square = document.createElement('canvas');
  square.width = 16; square.height = 16;
  const paint = square.getContext('2d');
  paint.fillStyle = 'rgb(51, 102, 153)';
  paint.fillRect(0, 0, 16, 16);
  paint.fillStyle = 'rgb(204, 51, 0)';
  paint.fillRect(0, 0, 8, 8);
  r['canvas.sameTwice'] = square.toDataURL() === square.toDataURL();
  const pixel = (x, y) => Array.from(paint.getImageData(x, y, 1, 1).data).join();
  r['canvas.pixels'] = [pixel(2, 2), pixel(12, 12)];
  for (const type of ['webgl', 'webgl2']) {
    const target = document.createElement('canvas');
    target.width = 4; target.height = 4;
    const gl = target.getContext(type);
    if (!gl) { r[`${type}.readPixels`] = null; continue; }
    gl.clearColor(0.2, 0.4, 0.6, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    const out = new Uint8Array(4 * 4 * 4);
    gl.readPixels(0, 0, 4, 4, gl.RGBA, gl.UNSIGNED_BYTE, out);
    r[`${type}.readPixels`] = [...new Set(Array.from({ length: 16 }, (_, i) => out.slice(i * 4, i * 4 + 4).join()))];
  }
  const offline = new OfflineAudioContext(1, 44100, 44100);
  const oscillator = offline.createOscillator();
  oscillator.type = 'triangle';
  oscillator.frequency.value = 10000;
  const compressor = offline.createDynamicsCompressor();
  oscillator.connect(compressor);
  compressor.connect(offline.destination);
  oscillator.start(0);
  r.audio = await hash(Array.from((await offline.startRendering()).getChannelData(0).slice(4500, 5000)));
  return r;
};

const { launchOptions } = await load('camoucat');
const { firefox } = await load('playwright-core');
const base = {
  executable_path: process.env.CAMOUFOX_EXECUTABLE || '/opt/camoufox/camoucat-bin', headless: false, os: 'linux',
  humanize: true, enable_cache: true, geoip: false, locale: 'en-AU', exclude_addons: ['UBO'],
  fingerprint, i_know_what_im_doing: true,
};
// The patched server's own code reads the saved values; the old stack has no such code to call.
const library = await import(pathToFileURL(path.join(serverDir, 'lib/stable-fingerprint.js')));
const warnings = [];
const options = library.launchOptionsWithIdentity
  ? await library.launchOptionsWithIdentity({
    file, fingerprint, launch: (extra) => launchOptions({ ...base, ...extra }),
    log: (level, message) => { if (level === 'warn') warnings.push(message); },
  })
  : await launchOptions(base);
options.firefoxUserPrefs = { ...options.firefoxUserPrefs, 'media.navigator.permission.disabled': true };

const html = `<!doctype html><meta charset="utf-8"><body><script>setTimeout(async () => {
let r; try { r = await (${probe})(${JSON.stringify(candidates)}); } catch (e) { r = { error: String(e) }; }
const p = document.createElement('pre'); p.id = 'r'; p.textContent = JSON.stringify(r); document.body.appendChild(p);
}, 1200);</script>`;
const server = http.createServer((request, response) => {
  response.setHeader('content-type', 'text/html; charset=utf-8');
  response.end(html);
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const browser = await firefox.launch(options);
let seen;
try {
  const context = await browser.newContext({ viewport: null, locale: 'en-AU', timezoneId: 'Australia/Melbourne' });
  const page = await context.newPage();
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  seen = JSON.parse(await page.locator('#r').textContent({ timeout: 60000 }));
} finally {
  await browser.close();
  server.close();
}
if (seen.error) throw new Error(seen.error);

if (record) {
  for (const key of Object.keys(seen)) if (/^canvas\.|\.readPixels$/.test(key)) delete seen[key];
  fs.writeFileSync(path.join(fixture, 'expected.json'), `${JSON.stringify(seen, null, 1)}\n`);
  console.log(`camofox-identity-check: recorded ${Object.keys(seen).length} signals`);
  process.exit(0);
}
const expected = {
  ...JSON.parse(read('expected.json')),
  // What was drawn, whatever was recorded.
  'canvas.sameTwice': true,
  'canvas.pixels': ['204,51,0,255', '51,102,153,255'],
  'webgl.readPixels': ['51,102,153,255'],
  'webgl2.readPixels': ['51,102,153,255'],
};
const differing = [...new Set([...Object.keys(expected), ...Object.keys(seen)])]
  .filter((key) => JSON.stringify(expected[key]) !== JSON.stringify(seen[key]));
for (const key of differing) {
  console.error(`camofox-identity-check: ${key}: recorded ${JSON.stringify(expected[key])?.slice(0, 300)}, `
    + `now ${JSON.stringify(seen[key])?.slice(0, 300)}`);
}
for (const message of warnings) console.error(`camofox-identity-check: ${message}`);
const ok = !differing.length && !warnings.length;
console.log(JSON.stringify({ ok, signals: Object.keys(seen).length, differing }));
process.exit(ok ? 0 : 1);
