// Differential fixture for the ABDM gateway HTTP behaviour: runs the OLD compiled AbdmGatewayAuthService and
// AbdmHealthRecordService (read-only) with Node's real fetch against a throwaway HTTP server on 127.0.0.1 (no other
// network), following the scenario scripts below, and records every request the old code sends plus what each call
// returns or throws. The Python test interprets the same scripts with httpx.MockTransport.
// Usage: node gen_gateway_fixture.js <out.json>
const path = require('path');
const fs = require('fs');
const http = require('http');
const crypto = require('crypto');
const BACKEND = process.env.VDA_OLD_BACKEND_DIR || path.resolve(__dirname, '../../../../Backend');
const { Logger } = require(path.join(BACKEND, 'node_modules/@nestjs/common'));
Logger.overrideLogger(false);
const D = (f) => require(path.join(BACKEND, 'dist/abdm/services', f));
const { AbdmGatewayAuthService } = D('abdm-gateway-auth.service.js');
const { AbdmEcdhService } = D('abdm-ecdh.service.js');
const { AbdmHealthRecordService } = D('abdm-health-record.service.js');
const { FhirNormalizerService } = D('fhir-normalizer.service.js');

const realFetch = globalThis.fetch;
globalThis.fetch = (url, init) => {
  let u;
  try { u = new URL(url); } catch { return realFetch(url, init); } // real fetch rejects the bad URL itself
  if (u.hostname !== '127.0.0.1' && u.hostname !== 'localhost') throw new Error('blocked non-local fetch ' + u.hostname);
  return realFetch(url, init);
};

const FHIR = {
  bundle: { resourceType: 'Bundle', entry: [{ resource: { resourceType: 'MedicationRequest', status: 'active', medicationCodeableConcept: { text: 'Amlodipine 5mg' }, dosageInstruction: [{ text: 'Once daily' }], authoredOn: '2026-11-02T09:00:00.000Z' } }, { resource: { resourceType: 'MedicationStatement', medicationCodeableConcept: { text: 'Metformin 500mg' }, effectiveDateTime: '2026-10-01T00:00:00.000Z' } }] },
  single: { resourceType: 'MedicationRequest', medicationCodeableConcept: { text: 'Paracetamol' }, authoredOn: '2026-09-09T00:00:00.000Z' },
};

const ok = (body, extra = {}) => ({ status: 200, body: JSON.stringify(body), ...extra });
const BASE = { abdmBaseUrl: '{gateway}/', abdmClientId: 'SBX_CLIENT_123', abdmClientSecret: 'SECRET_456', abdmHiuId: 'HIU-1', abdmXCmId: 'sbx', abdmCallbackUrl: 'https://vda.example.org//', abdmTimeoutMs: 300, abdmMaxRetries: 2 };
const TOKEN = ok({ accessToken: 'tok-1', expiresIn: 600 });
const DATES = { dateRangeStart: '2026-01-01T00:00:00.000Z', dateRangeEnd: '2026-06-30T12:00:00.000Z' };
const SUBJ = { sessionId: 's-1', tenantId: 't-1', subjectAbhaRef: 'abha-1', abdmConsentArtefactRef: 'consent-77' };
const fetchRec = (over = {}) => ({ op: 'fetchRecords', request: { subjectContext: SUBJ, categories: ['MEDICATION', 'ALLERGY'], ...DATES, ...over } });

const scenarios = [
  // ---- AbdmGatewayAuthService
  { name: 'auth success', responses: { sessions: [TOKEN] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth 401', responses: { sessions: [{ status: 401, body: 'Unauthorized client' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth 500 unicode body', responses: { sessions: [{ status: 500, body: '{"error":"सर्वर त्रुटि"}' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth missing accessToken', responses: { sessions: [ok({ expiresIn: 5 })] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth empty accessToken', responses: { sessions: [ok({ accessToken: '' })] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth not json', responses: { sessions: [{ status: 200, body: 'not json' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth empty body', responses: { sessions: [{ status: 200, body: '' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth null body', responses: { sessions: [{ status: 200, body: 'null' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth array body', responses: { sessions: [{ status: 200, body: '[1]' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth trailing data', responses: { sessions: [{ status: 200, body: '{"accessToken":"t"} x' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth html page', responses: { sessions: [{ status: 200, body: '<html><body>Bad Gateway</body></html>' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth bom json', responses: { sessions: [{ status: 200, body: '﻿{"accessToken":"bom-tok"}' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth 204', responses: { sessions: [{ status: 204, body: '' }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth 302', responses: { sessions: [{ status: 302, body: 'moved', headers: { location: '/elsewhere' } }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth 307 keeps POST', responses: { sessions: [{ status: 307, body: '', headers: { location: '/api/hiecm/gateway/v3/sessions' } }, TOKEN] }, actions: [{ op: 'authenticate' }] },
  { name: 'data request 303 to other path', responses: { sessions: [TOKEN], request: [{ status: 303, body: '', headers: { location: '/moved' } }, { status: 303, body: '', headers: { location: '/moved' } }], other: [{ status: 202, body: '' }, { status: 404, body: 'gone' }] }, actions: [fetchRec()] },
  { name: 'data request 307 cross-origin drops Authorization', responses: { sessions: [TOKEN], request: [{ status: 307, body: '', headers: { location: '{alt}/cross' } }], other: [{ status: 202, body: '' }] }, actions: [fetchRec()] },
  { name: 'auth redirect loop', responses: { sessions: Array.from({ length: 25 }, () => ({ status: 308, body: '', headers: { location: '/api/hiecm/gateway/v3/sessions' } })) }, actions: [{ op: 'authenticate' }] },
  { name: 'auth timeout', responses: { sessions: [{ ...TOKEN, delayHeadersMs: 900 }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth slow body after headers', responses: { sessions: [{ ...TOKEN, delayBodyMs: 700 }] }, actions: [{ op: 'authenticate' }] },
  { name: 'auth refused', config: { abdmBaseUrl: '{refused}' }, responses: {}, actions: [{ op: 'authenticate' }] },
  { name: 'auth url without scheme', config: { abdmBaseUrl: 'gateway.test' }, responses: {}, actions: [{ op: 'authenticate' }] },
  { name: 'auth missing secret', config: { abdmClientSecret: '' }, responses: {}, actions: [{ op: 'authenticate' }] },
  { name: 'auth missing base url', config: { abdmBaseUrl: null }, responses: {}, actions: [{ op: 'getAccessToken' }] },
  { name: 'auth trailing slashes and timeout default', config: { abdmBaseUrl: '{gateway}///', abdmTimeoutMs: 0 }, responses: { sessions: [TOKEN] }, actions: [{ op: 'authenticate' }] },
  { name: 'token cached', responses: { sessions: [TOKEN, ok({ accessToken: 'tok-2' })] }, actions: [{ op: 'getAccessToken' }, { op: 'getAccessToken' }, { op: 'clearCache' }, { op: 'getAccessToken' }] },
  { name: 'token within 60s margin not cached', responses: { sessions: [ok({ accessToken: 'a', expiresIn: 60 }), ok({ accessToken: 'b', expiresIn: 61 }), ok({ accessToken: 'c' })] }, actions: [{ op: 'getAccessToken' }, { op: 'getAccessToken' }, { op: 'getAccessToken' }] },
  { name: 'token expiresIn missing (1200)', responses: { sessions: [ok({ accessToken: 'a' }), ok({ accessToken: 'b' })] }, actions: [{ op: 'getAccessToken' }, { op: 'advanceClockMs', ms: 1139000 }, { op: 'getAccessToken' }, { op: 'advanceClockMs', ms: 2000 }, { op: 'getAccessToken' }] },
  { name: 'token expiresIn as string', responses: { sessions: [ok({ accessToken: 'a', expiresIn: '120' }), ok({ accessToken: 'b' })] }, actions: [{ op: 'getAccessToken' }, { op: 'getAccessToken' }] },
  { name: 'token expiresIn not a number', responses: { sessions: [ok({ accessToken: 'a', expiresIn: 'soon' }), ok({ accessToken: 'b' })] }, actions: [{ op: 'getAccessToken' }, { op: 'getAccessToken' }] },
  { name: 'token numeric accessToken', responses: { sessions: [ok({ accessToken: 12345 })], request: [{ status: 202, body: '' }] }, actions: [fetchRec()] },
  { name: 'authenticate bypasses cache', responses: { sessions: [TOKEN, ok({ accessToken: 'tok-2' })] }, actions: [{ op: 'getAccessToken' }, { op: 'authenticate' }, { op: 'getAccessToken' }] },
  // ---- fetchRecords / requestHealthInformation
  { name: 'fetch success', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }] }, actions: [fetchRec(), { op: 'transactionState' }] },
  { name: 'fetch default date range and consent', responses: { sessions: [TOKEN], request: [{ status: 200, body: '{}' }] }, actions: [fetchRec({ dateRangeStart: undefined, dateRangeEnd: undefined, subjectContext: { ...SUBJ, abdmConsentArtefactRef: undefined } })] },
  { name: 'fetch invalid start date', responses: { sessions: [TOKEN] }, actions: [fetchRec({ dateRangeStart: 'invalid' })] },
  { name: 'fetch data request 500 twice', responses: { sessions: [TOKEN], request: [{ status: 500, body: 'boom' }, { status: 500, body: 'boom again' }] }, actions: [fetchRec(), { op: 'transactionState' }] },
  { name: 'fetch second attempt succeeds', responses: { sessions: [TOKEN], request: [{ status: 503, body: 'busy' }, { status: 202, body: '' }] }, actions: [fetchRec()] },
  { name: 'fetch auth fails every attempt', responses: { sessions: [{ status: 401, body: 'nope' }, { status: 403, body: 'still nope' }] }, actions: [fetchRec()] },
  { name: 'fetch data request timeout, 3 retries', config: { abdmMaxRetries: 3 }, responses: { sessions: [TOKEN], request: [{ status: 202, body: '', delayHeadersMs: 900 }, { status: 202, body: '', delayHeadersMs: 900 }, { status: 202, body: '', delayHeadersMs: 900 }] }, actions: [fetchRec()] },
  { name: 'fetch error body slower than the signal', responses: { sessions: [TOKEN], request: [{ status: 400, body: 'bad', delayBodyMs: 900 }, { status: 400, body: 'bad', delayBodyMs: 900 }] }, actions: [fetchRec()] },
  { name: 'fetch success body slower than the signal', responses: { sessions: [TOKEN], request: [{ status: 202, body: 'x', delayBodyMs: 900 }] }, actions: [fetchRec()] },
  { name: 'fetch unconfigured', config: { abdmHiuId: '' }, responses: {}, actions: [fetchRec()] },
  { name: 'fetch maxRetries 0 means 2', config: { abdmMaxRetries: 0 }, responses: { sessions: [{ status: 500, body: 'x' }, { status: 500, body: 'y' }] }, actions: [fetchRec()] },
  // ---- processPushedDataNotification / notifyDataTransferStatus
  { name: 'push decrypts for a known transaction', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }], notify: [{ status: 202, body: '' }] }, actions: [fetchRec(), { op: 'push', payload: { transactionId: '$last', pageNumber: 1, pageCount: 2, entries: [{ content: { $encrypt: FHIR.bundle }, media: 'application/fhir+json', checksum: 'x', careContextReference: 'CC-9' }, { content: { $encrypt: FHIR.single }, media: 'application/fhir+json' }], keyMaterial: '$sender' } }, { op: 'transactionState' }] },
  { name: 'push known transaction without keyMaterial (plain)', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }], notify: [{ status: 500, body: 'ignored' }] }, actions: [fetchRec(), { op: 'push', payload: { transactionId: '$last', entries: [{ content: { $plain: FHIR.single } }] } }, { op: 'transactionState' }] },
  { name: 'push known transaction, ciphertext for another key', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }], notify: [{ status: 200, body: '' }] }, actions: [fetchRec(), { op: 'push', payload: { transactionId: '$last', entries: [{ content: { $plain: FHIR.bundle } }], keyMaterial: '$sender' } }, { op: 'transactionState' }] },
  { name: 'push unknown transaction', responses: { sessions: [TOKEN], notify: [{ status: 202, body: '' }] }, actions: [{ op: 'push', payload: { transactionId: 'txn-unknown', entries: [{ content: { $plain: FHIR.bundle } }], keyMaterial: '$sender' } }] },
  { name: 'push notify skipped without HIU id', config: { abdmHiuId: null }, responses: {}, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: [] } }] },
  { name: 'push notify auth fails softly', responses: { sessions: [{ status: 401, body: 'nope' }] }, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: [{ content: 'e30=' }] } }] },
  { name: 'push notify refused softly', config: { abdmBaseUrl: '{refused}' }, responses: {}, actions: [{ op: 'push', payload: { transactionId: 7, entries: [] } }] },
  { name: 'push null entry throws', responses: {}, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: [null] } }] },
  { name: 'push numeric content throws', responses: {}, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: [{ content: 5 }] } }] },
  { name: 'push string entries throw', responses: {}, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: 'ab' } }] },
  { name: 'push object entries throw', responses: {}, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: { length: 1 } } }] },
  { name: 'push known transaction, keyMaterial without dhPublicKey throws', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }] }, actions: [fetchRec(), { op: 'push', payload: { transactionId: '$last', entries: [{ content: 'e30=' }], keyMaterial: { nonce: 'AAAA' } } }] },
  { name: 'push known transaction, keyMaterial string throws', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }] }, actions: [fetchRec(), { op: 'push', payload: { transactionId: '$last', entries: [{ content: 'e30=' }], keyMaterial: 'x' } }] },
  { name: 'push unknown transaction ignores keyMaterial', responses: { sessions: [TOKEN], notify: [{ status: 202, body: '' }] }, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: [{ content: 'e30=' }], keyMaterial: 'x' } }] },
  { name: 'push bad JSON content is normalised as rawText', responses: { sessions: [TOKEN], request: [{ status: 202, body: '' }], notify: [{ status: 202, body: '' }] }, actions: [fetchRec(), { op: 'push', payload: { transactionId: '$last', entries: [{ content: Buffer.from('not json at all').toString('base64') }, { content: [123, 125] }] } }, { op: 'transactionState' }] },
  { name: 'push content JSON null throws in the normalizer', responses: {}, actions: [{ op: 'push', payload: { transactionId: 'txn-x', entries: [{ content: Buffer.from('null').toString('base64') }] } }] },
];

// ---- runtime
let script = {}; let log = [];
const server = http.createServer((req, res) => {
  let body = '';
  req.on('data', (c) => (body += c));
  req.on('end', () => {
    const p = req.url;
    const key = p.endsWith('/sessions') ? 'sessions' : p.endsWith('/request') ? 'request' : p.endsWith('/notify') ? 'notify' : 'other';
    const h = req.headers;
    log.push({ path: p, method: req.method, headers: { 'content-type': h['content-type'], 'request-id': h['request-id'], timestamp: h['timestamp'], 'x-cm-id': h['x-cm-id'], 'x-hiu-id': h['x-hiu-id'], authorization: h['authorization'] }, body });
    const r = (script[key] || []).shift() || { status: 599, body: 'no scripted response' };
    setTimeout(() => {
      const hs = { ...(r.headers || {}) };
      if (hs.location) hs.location = hs.location.replace('{alt}', `http://localhost:${server.address().port}`);
      res.writeHead(r.status, { 'content-type': 'text/plain; charset=utf-8', ...hs });
      res.flushHeaders();
      setTimeout(() => res.end(r.body), r.delayBodyMs || 0);
    }, r.delayHeadersMs || 0);
  });
});

function senderKeys() {
  const { privateKey, publicKey } = crypto.generateKeyPairSync('x25519');
  return { priv: privateKey, pub: publicKey.export({ type: 'spki', format: 'der' }).toString('base64'), nonce: crypto.randomBytes(32).toString('base64') };
}
function encrypt(obj, tx, sender) {
  const hiuPub = crypto.createPublicKey({ key: Buffer.from(tx.keyPair.publicKeyBase64, 'base64'), format: 'der', type: 'spki' });
  const shared = crypto.diffieHellman({ privateKey: sender.priv, publicKey: hiuPub });
  const salt = Buffer.concat([Buffer.from(tx.keyPair.nonceBase64, 'base64'), Buffer.from(sender.nonce, 'base64')]);
  const key = Buffer.from(crypto.hkdfSync('sha256', shared, salt, Buffer.from(''), 32));
  const iv = crypto.randomBytes(12); const c = crypto.createCipheriv('aes-256-gcm', key, iv);
  const ct = Buffer.concat([c.update(JSON.stringify(obj)), c.final()]);
  return Buffer.concat([iv, ct, c.getAuthTag()]).toString('base64');
}

(async () => {
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  const dead = http.createServer(); await new Promise((r) => dead.listen(0, '127.0.0.1', r));
  const deadPort = dead.address().port; await new Promise((r) => dead.close(r));
  const out = [];
  for (const sc of scenarios) {
    script = JSON.parse(JSON.stringify(sc.responses)); log = [];
    const cfg = { ...BASE, ...(sc.config || {}) };
    for (const k of Object.keys(cfg)) if (typeof cfg[k] === 'string') cfg[k] = cfg[k].replace('{gateway}', `http://127.0.0.1:${port}`).replace('{refused}', `http://127.0.0.1:${deadPort}`);
    let clockOffset = 0; const realNow = Date.now; Date.now = () => realNow() + clockOffset;
    const auth = new AbdmGatewayAuthService(cfg);
    const svc = new AbdmHealthRecordService(cfg, auth, new AbdmEcdhService(), new FhirNormalizerService());
    let lastTx;
    const results = [];
    for (const a of sc.actions) {
      const t0 = realNow();
      try {
        let r;
        if (a.op === 'authenticate') r = await auth.authenticate();
        else if (a.op === 'getAccessToken') r = await auth.getAccessToken();
        else if (a.op === 'clearCache') r = auth.clearCache();
        else if (a.op === 'advanceClockMs') { clockOffset += a.ms; r = null; }
        else if (a.op === 'fetchRecords') {
          const req = { ...a.request };
          for (const k of ['dateRangeStart', 'dateRangeEnd']) if (req[k] !== undefined) req[k] = new Date(req[k]);
          const before = log.length;
          r = await svc.fetchRecords(req);
          const hi = log.slice(before).filter((l) => l.path.endsWith('/request'));
          if (hi.length) lastTx = hi[hi.length - 1].headers['request-id'];
        } else if (a.op === 'transactionState') {
          r = svc.getTransactionState(lastTx) ?? null;
          if (r) r = JSON.parse(JSON.stringify({ ...r, keyPairPublicKeyMatchesRequest: undefined }));
        } else if (a.op === 'push') {
          const p = JSON.parse(JSON.stringify(a.payload));
          const tx = svc.getTransactionState(lastTx);
          const sender = senderKeys();
          if (p.transactionId === '$last') p.transactionId = lastTx;
          if (p.keyMaterial === '$sender') p.keyMaterial = { cryptoAlg: 'ECDH', curve: 'Curve25519', dhPublicKey: { expiry: '2026-12-31T00:00:00.000Z', parameters: 'Curve25519/32byte random key', keyValue: sender.pub }, nonce: sender.nonce };
          if (Array.isArray(p.entries)) for (const e of p.entries) if (e && e.content && e.content.$encrypt) e.content = encrypt(e.content.$encrypt, tx, sender); else if (e && e.content && e.content.$plain) e.content = Buffer.from(JSON.stringify(e.content.$plain)).toString('base64');
          r = await svc.processPushedDataNotification(p);
        }
        results.push({ op: a.op, result: r === undefined ? null : r, elapsedMs: realNow() - t0 });
      } catch (e) {
        results.push({ op: a.op, throws: e.message, errorName: e.name, elapsedMs: realNow() - t0 });
      }
    }
    Date.now = realNow;
    out.push({ ...sc, results, requests: log, ranAt: new Date().toISOString() });
  }
  server.close();
  fs.writeFileSync(process.argv[2], JSON.stringify({ generator: 'gen_gateway_fixture.js', node: process.version, base: BASE, fhir: FHIR, scenarios: out }, null, 1));
  console.log('scenarios', out.length);
  for (const s of out) console.log(s.name.padEnd(60), JSON.stringify(s.results.map((r) => r.throws ? 'THROW ' + r.throws : r.result)).slice(0, 150), s.requests.length);
})();
