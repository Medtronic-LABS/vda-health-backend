// Differential fixture for AbdmEcdhService.decryptPayload: runs the OLD compiled code (read-only) and records what it
// returns (or throws) for HIP-style encrypted payloads and for every fallback path.
// Usage: node gen_ecdh_fixture.js <py_keys.json> <out.json>   (no network: only node:crypto)
const path = require('path');
const fs = require('fs');
const crypto = require('crypto');
const BACKEND = process.env.VDA_OLD_BACKEND_DIR || path.resolve(__dirname, '../../../../Backend');
const { Logger } = require(path.join(BACKEND, 'node_modules/@nestjs/common'));
Logger.overrideLogger(false);
const { AbdmEcdhService } = require(path.join(BACKEND, 'dist/abdm/services/abdm-ecdh.service.js'));
const svc = new AbdmEcdhService();
const py = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));

let seed = 12345;
const rnd = (n) => { const b = Buffer.alloc(n); for (let i = 0; i < n; i++) { seed = (seed * 1103515245 + 12345) & 0x7fffffff; b[i] = seed >> 16 & 255; } return b; };

function hipEncrypt(plain, hiuPubB64, senderPrivB64, hiuNonceB64, senderNonceB64, opts = {}) {
  const priv = crypto.createPrivateKey({ key: Buffer.from(senderPrivB64, 'base64'), format: 'der', type: 'pkcs8' });
  const pub = crypto.createPublicKey({ key: Buffer.from(hiuPubB64, 'base64'), format: 'der', type: 'spki' });
  const shared = crypto.diffieHellman({ privateKey: priv, publicKey: pub });
  const salt = Buffer.concat([Buffer.from(hiuNonceB64, 'base64'), Buffer.from(senderNonceB64, 'base64')]);
  const key = Buffer.from(crypto.hkdfSync('sha256', shared, salt, Buffer.from(''), 32));
  const iv = rnd(12);
  const c = crypto.createCipheriv('aes-256-gcm', key, iv);
  const ct = Buffer.concat([c.update(plain), c.final()]);
  return Buffer.concat([iv, ct, c.getAuthTag()]);
}

const fhir = [
  { resourceType: 'Bundle', type: 'collection', entry: [{ resource: { resourceType: 'MedicationRequest', status: 'active', medicationCodeableConcept: { text: 'Amlodipine 5mg', coding: [{ system: 'http://snomed.info/sct', code: '386864001' }] }, dosageInstruction: [{ text: 'Once daily' }], authoredOn: '2026-11-02T09:00:00Z' } }, { resource: { resourceType: 'Observation', status: 'final', code: { text: 'HbA1c' }, valueQuantity: { value: 7.1, unit: '%' }, effectiveDateTime: '2026-10-01' } }] },
  { resourceType: 'Condition', code: { text: 'मधुमेह (Type 2 diabetes)' }, clinicalStatus: { coding: [{ code: 'active' }] }, onsetDateTime: '2024-01-15' },
  { resourceType: 'AllergyIntolerance', code: { text: 'Penicillin' }, reaction: [{ manifestation: [{ text: 'Rash 😀' }], severity: 'moderate' }] },
  { resourceType: 'Bundle', entry: Array.from({ length: 40 }, (_, i) => ({ resource: { resourceType: 'MedicationRequest', id: `med-${i}`, medicationCodeableConcept: { text: `Drug ${i}` } } })) },
];

const cases = [];
function add(name, args) {
  let out;
  try { out = { result: svc.decryptPayload(args) }; } catch (e) { out = { throws: e.message }; }
  cases.push({ name, args, ...out });
}

const nodeHiu = [svc.generateKeyPair(), svc.generateKeyPair(24), svc.generateKeyPair(1)];
const nodeSender = [svc.generateKeyPair(), svc.generateKeyPair()];
const pairs = [];
for (const h of nodeHiu) for (const s of nodeSender) pairs.push(['node-hiu/node-sender', h, s]);
for (const h of py.hiu) pairs.push(['py-hiu/node-sender', h, nodeSender[0]]);
for (const s of py.sender) pairs.push(['node-hiu/py-sender', nodeHiu[0], s]);
for (let i = 0; i < py.hiu.length; i++) pairs.push(['py-hiu/py-sender', py.hiu[i], py.sender[i]]);

const plains = [
  ...fhir.map((f) => Buffer.from(JSON.stringify(f))),
  Buffer.from(JSON.stringify(fhir[0], null, 2)),
  Buffer.from(''), Buffer.from('x'), Buffer.from('ok'),
  Buffer.from([0xff, 0xfe, 0x41, 0xc3, 0x28, 0xe2, 0x82, 0x41, 0xf0, 0x9f, 0x98]),
  Buffer.from('﻿{"resourceType":"Condition"}'),
  rnd(64), rnd(300),
];
pairs.forEach(([kind, h, s], pi) => {
  plains.forEach((p, i) => {
    const buf = hipEncrypt(p, h.publicKeyBase64, s.privateKeyBase64, h.nonceBase64, s.nonceBase64);
    add(`encrypted ${kind} #${pi} plaintext ${i}`, { encryptedContentBase64: buf.toString('base64'), hiuPrivateKeyBase64: h.privateKeyBase64, senderPublicKeyBase64: s.publicKeyBase64, hiuNonceBase64: h.nonceBase64, senderNonceBase64: s.nonceBase64 });
  });
});

const H = nodeHiu[0], S = nodeSender[0], P = py.hiu[0];
const base = (enc, over = {}) => ({ encryptedContentBase64: enc, hiuPrivateKeyBase64: H.privateKeyBase64, senderPublicKeyBase64: S.publicKeyBase64, hiuNonceBase64: H.nonceBase64, senderNonceBase64: S.nonceBase64, ...over });
const good = hipEncrypt(Buffer.from(JSON.stringify(fhir[0])), H.publicKeyBase64, S.privateKeyBase64, H.nonceBase64, S.nonceBase64);
const goodB64 = good.toString('base64');

// encoding variants Node's lenient base64 accepts
add('ciphertext base64url', base(good.toString('base64url')));
add('ciphertext MIME line breaks', base(goodB64.replace(/(.{76})/g, '$1\r\n')));
add('ciphertext with spaces and junk', base(goodB64.split('').join(' ').replace(/A/g, 'A*')));
add('ciphertext padding then garbage', base(goodB64 + '==QUJD'));
add('ciphertext with = in the middle', base(goodB64.slice(0, 40) + '=' + goodB64.slice(40)));
add('nonce base64url and whitespace', base(goodB64, { hiuNonceBase64: Buffer.from(H.nonceBase64, 'base64').toString('base64url'), senderNonceBase64: ' ' + S.nonceBase64 + '\n' }));
// GCM failures -> fallback to plain decode of the ciphertext
const flip = (b, i) => { const c = Buffer.from(b); c[i] ^= 1; return c.toString('base64'); };
add('bad tag', base(flip(good, good.length - 1)));
add('bad ciphertext byte', base(flip(good, 20)));
add('bad iv', base(flip(good, 0)));
add('truncated by one byte', base(good.subarray(0, good.length - 1).toString('base64')));
add('nonces swapped', base(goodB64, { hiuNonceBase64: S.nonceBase64, senderNonceBase64: H.nonceBase64 }));
add('sender nonce missing (empty)', base(goodB64, { senderNonceBase64: '' }));
add('wrong sender key', base(goodB64, { senderPublicKeyBase64: nodeSender[1].publicKeyBase64 }));
add('wrong hiu private key', base(goodB64, { hiuPrivateKeyBase64: nodeHiu[1].privateKeyBase64 }));
// short buffers (<= 28 bytes): returned as text after a successful key derivation
for (const t of ['', 'a', 'hello', 'x'.repeat(28), 'x'.repeat(29), 'नमस्ते दुनिया', '{"resourceType":"Patient"}'])
  add(`plain text ${JSON.stringify(t).slice(0, 20)} (${Buffer.byteLength(t)} bytes)`, base(Buffer.from(t).toString('base64')));
add('spec case 2: plain base64 JSON', base(Buffer.from(JSON.stringify({ resourceType: 'MedicationRequest', medicationName: 'Paracetamol' })).toString('base64'), { hiuPrivateKeyBase64: P.privateKeyBase64, senderPublicKeyBase64: py.sender[0].publicKeyBase64 }));
add('plain long FHIR', base(Buffer.from(JSON.stringify(fhir[1])).toString('base64')));
// bad keys
const p256 = crypto.generateKeyPairSync('ec', { namedCurve: 'P-256' });
const p256b = crypto.generateKeyPairSync('ec', { namedCurve: 'P-256' });
const x448 = crypto.generateKeyPairSync('x448');
const ed = crypto.generateKeyPairSync('ed25519');
const der = (k, t) => k.export({ type: t, format: 'der' }).toString('base64');
const zeroSpki = Buffer.concat([Buffer.from('302a300506032b656e032100', 'hex'), Buffer.alloc(32)]).toString('base64');
const onePoint = Buffer.concat([Buffer.from('302a300506032b656e032100', 'hex'), Buffer.from([1, ...Buffer.alloc(31)])]).toString('base64');
const keyCases = {
  'junk private key': { hiuPrivateKeyBase64: 'bm90IGEga2V5' },
  'empty private key': { hiuPrivateKeyBase64: '' },
  'public key as private key': { hiuPrivateKeyBase64: H.publicKeyBase64 },
  'private key as public key': { senderPublicKeyBase64: S.privateKeyBase64 },
  'junk public key': { senderPublicKeyBase64: '!!!' },
  'empty public key': { senderPublicKeyBase64: '' },
  'P-256 sender vs X25519 private': { senderPublicKeyBase64: der(p256.publicKey, 'spki') },
  'X448 sender vs X25519 private': { senderPublicKeyBase64: der(x448.publicKey, 'spki') },
  'Ed25519 sender': { senderPublicKeyBase64: der(ed.publicKey, 'spki') },
  'Ed25519 private': { hiuPrivateKeyBase64: der(ed.privateKey, 'pkcs8') },
  'all-zero X25519 point': { senderPublicKeyBase64: zeroSpki },
  'low-order X25519 point (1)': { senderPublicKeyBase64: onePoint },
  'truncated private DER': { hiuPrivateKeyBase64: Buffer.from(H.privateKeyBase64, 'base64').subarray(0, 40).toString('base64') },
  'truncated public DER': { senderPublicKeyBase64: Buffer.from(S.publicKeyBase64, 'base64').subarray(0, 40).toString('base64') },
  'private key with trailing bytes': { hiuPrivateKeyBase64: Buffer.concat([Buffer.from(H.privateKeyBase64, 'base64'), Buffer.from([0, 1, 2])]).toString('base64') },
  'public key with trailing bytes': { senderPublicKeyBase64: Buffer.concat([Buffer.from(S.publicKeyBase64, 'base64'), Buffer.from([0])]).toString('base64') },
};
for (const [n, over] of Object.entries(keyCases)) add(n, base(goodB64, over));
// P-256 on both sides: Node's diffieHellman does EC-DH, so a P-256 "HIP" payload decrypts
{
  const shared = crypto.diffieHellman({ privateKey: p256b.privateKey, publicKey: p256.publicKey });
  const salt = Buffer.concat([Buffer.from(H.nonceBase64, 'base64'), Buffer.from(S.nonceBase64, 'base64')]);
  const key = Buffer.from(crypto.hkdfSync('sha256', shared, salt, Buffer.from(''), 32));
  const iv = rnd(12); const c = crypto.createCipheriv('aes-256-gcm', key, iv);
  const ct = Buffer.concat([c.update('{"resourceType":"Observation","code":{"text":"P-256"}}'), c.final()]);
  add('P-256 both sides', base(Buffer.concat([iv, ct, c.getAuthTag()]).toString('base64'), { hiuPrivateKeyBase64: der(p256.privateKey, 'pkcs8'), senderPublicKeyBase64: der(p256b.publicKey, 'spki') }));
}
// junk base64 / non-string inputs
for (const junk of ['@@@@', '====', 'Y', 'YQ=YQ', '日本語', 'é' + Buffer.from('{"a":1}').toString('base64'), '\u0000\u0001', '-_-_-_-_'.repeat(5)]) add(`junk content ${JSON.stringify(junk)}`, base(junk));
add('content is a number', base(12345));
add('content is null', base(null));
add('content is an array of bytes', base([123, 34, 97, 34, 58, 49, 125]));
add('content is an array of 40 mixed values', base([...Array(40)].map((_, i) => [i, '7', true, null, 300, -1, 2.9, 'x', [5], {}][i % 10])));
add('content is a Buffer-shaped object', base({ type: 'Buffer', data: [104, 105] }));
add('content is an array-like object', base({ length: 3, 0: 72, 1: '105', 2: 33 }));
add('content is an object with non-numeric length', base({ length: 'x', 0: 1 }));
add('content is a plain object', base({ a: 1 }));
add('content is true', base(true));
add('sender nonce is a number', base(goodB64, { senderNonceBase64: 5 }));
add('sender nonce is undefined', base(goodB64, { senderNonceBase64: undefined }));
add('sender key undefined', base(goodB64, { senderPublicKeyBase64: undefined }));
add('sender nonce is an array', base(goodB64, { senderNonceBase64: [1, 2, 3] }));
// random fallback fuzz: random base64 with valid keys (most > 28 bytes fail GCM; the rest decode)
for (let i = 0; i < 150; i++) add(`random bytes ${i}`, base(rnd(1 + (i * 7) % 90).toString('base64')));

// key pair shape from the old code
const kp = svc.generateKeyPair(24);
const shape = {
  privateKeyDerHexPrefix: Buffer.from(kp.privateKeyBase64, 'base64').subarray(0, 16).toString('hex'),
  privateKeyLength: Buffer.from(kp.privateKeyBase64, 'base64').length,
  publicKeyDerHexPrefix: Buffer.from(kp.publicKeyBase64, 'base64').subarray(0, 12).toString('hex'),
  publicKeyLength: Buffer.from(kp.publicKeyBase64, 'base64').length,
  nonceLength: Buffer.from(kp.nonceBase64, 'base64').length,
  keys: Object.keys(kp), keyMaterialKeys: Object.keys(kp.keyMaterial), dhPublicKeyKeys: Object.keys(kp.keyMaterial.dhPublicKey),
  cryptoAlg: kp.keyMaterial.cryptoAlg, curve: kp.keyMaterial.curve, parameters: kp.keyMaterial.dhPublicKey.parameters,
};
// Node imports the Python-generated keys
const pyImport = py.hiu.concat(py.sender).map((k) => {
  const priv = crypto.createPrivateKey({ key: Buffer.from(k.privateKeyBase64, 'base64'), format: 'der', type: 'pkcs8' });
  const pub = crypto.createPublicKey({ key: Buffer.from(k.publicKeyBase64, 'base64'), format: 'der', type: 'spki' });
  return { type: priv.asymmetricKeyType, publicMatches: crypto.createPublicKey(priv).export({ type: 'spki', format: 'der' }).toString('base64') === pub.export({ type: 'spki', format: 'der' }).toString('base64') };
});
// undefined args do not survive JSON: mark them
for (const c of cases) for (const k of Object.keys(c.args)) if (c.args[k] === undefined) c.args[k] = { $undefined: true };
fs.writeFileSync(process.argv[3], JSON.stringify({ generator: 'gen_ecdh_fixture.js', node: process.version, keyPairShape: shape, pythonKeysImportedByNode: pyImport, cases }, null, 1));
console.log('cases', cases.length, 'throws', cases.filter((c) => c.throws).length);
