// Phase 0 step 4: list every Jest test case in the old backend for tests/traceability.csv.
// Usage: node tools/extract_jest_cases.mjs ../Backend > tests/traceability.csv
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(process.argv[2] || process.env.VDA_OLD_BACKEND_DIR || '../Backend');
const require = createRequire(path.join(root, 'package.json'));
const ts = require('typescript');

function walk(dir, out = []) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    if (e.name === 'node_modules' || e.name === 'dist') continue;
    const p = path.join(dir, e.name);
    if (e.isDirectory()) walk(p, out);
    else if (/\.(spec|e2e-spec)\.ts$/.test(e.name)) out.push(p);
  }
  return out;
}

const csv = v => `"${String(v).replace(/"/g, '""')}"`;
const rows = [];
const files = [...walk(path.join(root, 'src')), ...walk(path.join(root, 'test'))].sort();

for (const file of files) {
  const src = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true);
  const visit = (node, suites) => {
    if (ts.isCallExpression(node)) {
      let callee = node.expression, each = false, mod = '';
      // it.each(...)('name', fn)  -> callee is a CallExpression
      if (ts.isCallExpression(callee)) { each = true; callee = callee.expression; }
      if (ts.isPropertyAccessExpression(callee)) {
        mod = callee.name.text; // skip / only / each / todo
        if (mod === 'each') each = true;
        callee = callee.expression;
      }
      const name = ts.isIdentifier(callee) ? callee.text : '';
      const arg = node.arguments[0];
      const title = arg && (ts.isStringLiteral(arg) || ts.isNoSubstitutionTemplateLiteral(arg) || ts.isTemplateExpression(arg))
        ? arg.getText(src).slice(1, -1) : '';
      if (['describe', 'xdescribe', 'fdescribe'].includes(name) && title) {
        node.arguments.slice(1).forEach(a => ts.forEachChild(a, c => visit(c, [...suites, title])));
        return;
      }
      if (['it', 'test', 'xit', 'fit', 'xtest'].includes(name) && title) {
        const line = src.getLineAndCharacterOfPosition(node.getStart()).line + 1;
        const flags = [each ? 'each' : '', ['skip', 'todo'].includes(mod) || name.startsWith('x') ? 'skipped' : ''].filter(Boolean).join('+');
        rows.push([path.relative(root, file), line, suites.join(' > '), title, flags]);
        return;
      }
    }
    ts.forEachChild(node, c => visit(c, suites));
  };
  visit(src, []);
}

console.log(['old_file', 'line', 'describe', 'test', 'flags', 'pytest_node_id', 'status', 'notes'].join(','));
for (const r of rows) console.log([...r.map(csv), '', 'not_started', ''].join(','));
console.error(`${files.length} spec files, ${rows.length} test cases`);
