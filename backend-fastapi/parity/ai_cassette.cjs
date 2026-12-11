// Record/replay layer for outbound AI calls (Gemini, Sarvam, Sravaani, Dhvaani) — parity check 3.
// Loaded into the OLD backend with `node -r ../vda-backend-fastapi/parity/ai_cassette.cjs dist/main`,
// so the NestJS code is not modified. It wraps globalThis.fetch.
//
//   PARITY_AI_MODE=record  call the real provider and save request+response to PARITY_AI_DIR
//   PARITY_AI_MODE=replay  answer from PARITY_AI_DIR only; a request with no recording gets HTTP 599
//   (unset)               do nothing
//
// A recording is keyed by sha256(method, URL without secrets, canonical JSON body), plus a counter for
// repeated identical calls. The new backend must send byte-identical prompts to hit the same recording,
// which is exactly what check 3 needs to prove. API keys are stripped before anything is written.
'use strict';
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const MODE = process.env.PARITY_AI_MODE || '';
const DIR = process.env.PARITY_AI_DIR || path.join(__dirname, '..', 'golden', 'ai_cassettes');
const HOSTS = (process.env.PARITY_AI_HOSTS || 'generativelanguage.googleapis.com,api.sarvam.ai')
  .split(',').map((h) => h.trim()).filter(Boolean);
// Self-hosted voice hosts come from .env, which NestJS loads after this file runs, so read them per call.
function aiHosts() {
  const extra = [process.env.SRAVAANI_BASE_URL, process.env.DHVAANI_BASE_URL]
    .filter(Boolean).map((u) => { try { return new URL(u).host; } catch { return ''; } }).filter(Boolean);
  return new Set([...HOSTS, ...extra]);
}
const counters = new Map();

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') {
    return Object.keys(value).sort().reduce((o, k) => { o[k] = canonical(value[k]); return o; }, {});
  }
  return value;
}
function cleanUrl(u) {
  const url = new URL(u);
  for (const k of ['key', 'api_key', 'apikey']) url.searchParams.delete(k);
  return url.toString();
}
async function bodyText(init) {
  const b = init && init.body;
  if (b == null) return '';
  if (typeof b === 'string') return b;
  if (b instanceof URLSearchParams) return b.toString();
  if (typeof FormData !== 'undefined' && b instanceof FormData) {
    const parts = [];
    for (const [k, v] of b.entries()) {
      if (typeof v === 'string') parts.push([k, v]);
      else { const buf = Buffer.from(await v.arrayBuffer()); parts.push([k, `file:${v.name || ''}:${v.type || ''}:sha256=${crypto.createHash('sha256').update(buf).digest('hex')}`]); }
    }
    return JSON.stringify(parts);
  }
  if (b instanceof ArrayBuffer || ArrayBuffer.isView(b)) return `bytes:sha256=${crypto.createHash('sha256').update(Buffer.from(b)).digest('hex')}`;
  return String(b);
}
function keyFor(method, url, text) {
  let norm = text;
  try { norm = JSON.stringify(canonical(JSON.parse(text))); } catch { /* not JSON */ }
  // Per-run ids (e.g. the mobile user id in the RBAC prompt block) must not change the key; same rule as normalise.py.
  norm = norm.replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, '<uuid>');
  const h = crypto.createHash('sha256').update(`${method}\n${url}\n${norm}`).digest('hex').slice(0, 24);
  const n = (counters.get(h) || 0) + 1;
  counters.set(h, n);
  return { hash: h, file: path.join(DIR, `${h}-${n}.json`), norm };
}

if (MODE === 'record' || MODE === 'replay') {
  fs.mkdirSync(DIR, { recursive: true });
  const realFetch = globalThis.fetch;
  globalThis.fetch = async function parityFetch(input, init = {}) {
    const rawUrl = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    let host = '';
    try { host = new URL(rawUrl).host; } catch { /* relative */ }
    if (!aiHosts().has(host)) return realFetch(input, init);
    const method = (init.method || 'GET').toUpperCase();
    const url = cleanUrl(rawUrl);
    const text = await bodyText(init);
    const { file, norm } = keyFor(method, url, text);
    if (MODE === 'replay') {
      if (!fs.existsSync(file)) {
        console.error(`[parity-ai] MISS ${method} ${url} -> ${path.basename(file)}`);
        return new Response(JSON.stringify({ error: 'parity cassette miss' }), { status: 599, headers: { 'content-type': 'application/json' } });
      }
      const rec = JSON.parse(fs.readFileSync(file, 'utf8'));
      const body = rec.response.bodyBase64 != null ? Buffer.from(rec.response.bodyBase64, 'base64') : rec.response.body;
      return new Response(body, { status: rec.response.status, headers: rec.response.headers });
    }
    fs.mkdirSync(DIR, { recursive: true });
    const resp = await realFetch(input, init);
    const buf = Buffer.from(await resp.clone().arrayBuffer());
    const ctype = resp.headers.get('content-type') || '';
    const isText = /json|text/.test(ctype);
    fs.writeFileSync(file, JSON.stringify({
      request: { method, url, body: norm.length > 200000 ? `<${norm.length} chars>` : norm },
      response: { status: resp.status, headers: { 'content-type': ctype }, ...(isText ? { body: buf.toString('utf8') } : { bodyBase64: buf.toString('base64') }) },
    }, null, 2));
    return resp;
  };
  console.log(`[parity-ai] mode=${MODE} dir=${DIR} hosts=${HOSTS.join(',')} + SRAVAANI/DHVAANI from env`);
}
