// Phase 0 step 1 helper: inventory every NestJS route with its inputs, guards and source location.
// Usage: node tools/extract_routes.mjs ../Backend > contract/routes.inventory.json
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(process.argv[2] || process.env.VDA_OLD_BACKEND_DIR || '../Backend');
const ts = createRequire(path.join(root, 'package.json'))('typescript');
const walk = (d, o = []) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, e.name); if (e.isDirectory()) walk(p, o); else if (e.name.endsWith('.controller.ts')) o.push(p); } return o; };
const HTTP = ['Get', 'Post', 'Put', 'Patch', 'Delete'];
const decos = n => (ts.canHaveDecorators?.(n) ? ts.getDecorators(n) : n.decorators) || [];
const dname = d => { const e = d.expression; return ts.isCallExpression(e) ? e.expression.getText() : e.getText(); };
const dargs = d => (ts.isCallExpression(d.expression) ? d.expression.arguments.map(a => a.getText()) : []);
const unq = s => (s || '').replace(/^['"`]|['"`]$/g, '');
const out = [];
for (const file of walk(path.join(root, 'src')).sort()) {
  const src = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true);
  ts.forEachChild(src, node => {
    if (!ts.isClassDeclaration(node)) return;
    const cd = decos(node);
    const ctrl = cd.find(d => dname(d) === 'Controller');
    if (!ctrl) return;
    const base = unq(dargs(ctrl)[0]);
    const classGuards = cd.filter(d => dname(d) === 'UseGuards').flatMap(dargs);
    for (const m of node.members) {
      if (!ts.isMethodDeclaration(m)) continue;
      const md = decos(m);
      const h = md.find(d => HTTP.includes(dname(d)));
      if (!h) continue;
      const sub = unq(dargs(h)[0]);
      const params = m.parameters.map(p => {
        const pd = decos(p)[0];
        return { kind: pd ? dname(pd) : 'none', key: pd ? unq(dargs(pd)[0]) : '', name: p.name.getText(), type: p.type ? p.type.getText() : 'any' };
      });
      out.push({
        method: dname(h).toUpperCase(),
        path: ('/' + [base, sub].filter(Boolean).join('/')).replace(/\/+/g, '/').replace(/\/$/, '') || '/',
        handler: `${node.name.text}.${m.name.getText()}`,
        file: path.relative(root, file),
        line: src.getLineAndCharacterOfPosition(m.getStart()).line + 1,
        guards: [...classGuards, ...md.filter(d => dname(d) === 'UseGuards').flatMap(dargs)],
        httpCode: md.filter(d => dname(d) === 'HttpCode').flatMap(dargs)[0] || null,
        headers: md.filter(d => dname(d) === 'Header').map(d => dargs(d).join(': ')),
        interceptors: md.filter(d => dname(d) === 'UseInterceptors').flatMap(dargs),
        returnType: m.type ? m.type.getText() : null,
        params,
      });
    }
  });
}
console.log(JSON.stringify(out, null, 2));
console.error(`${out.length} routes`);
