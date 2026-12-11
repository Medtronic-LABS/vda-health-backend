// Contract cleanup: read class-validator rules from every DTO class in the old backend and emit JSON Schemas.
// Usage: node tools/extract_dtos.mjs ../Backend > contract/dto.schemas.json
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(process.argv[2] || process.env.VDA_OLD_BACKEND_DIR || '../Backend');
const ts = createRequire(path.join(root, 'package.json'))('typescript');
const files = [];
(function walk(d) { for (const e of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, e.name); if (e.isDirectory()) walk(p); else if (p.endsWith('.ts') && !p.endsWith('.spec.ts')) files.push(p); } })(path.join(root, 'src'));
const decos = n => (ts.canHaveDecorators?.(n) ? ts.getDecorators(n) : n.decorators) || [];
const out = {};
const lit = (src, a) => { try { return JSON.parse(a.getText(src).replace(/'/g, '"')); } catch { return a.getText(src); } };
for (const f of files) {
  const text = fs.readFileSync(f, 'utf8');
  if (!/class-validator/.test(text)) continue;
  const src = ts.createSourceFile(f, text, ts.ScriptTarget.Latest, true);
  ts.forEachChild(src, node => {
    if (!ts.isClassDeclaration(node) || !node.name) return;
    const schema = { type: 'object', properties: {}, required: [], 'x-vda-source': `${path.relative(root, f)}:${src.getLineAndCharacterOfPosition(node.getStart()).line + 1}` };
    if (node.heritageClauses) schema['x-vda-extends'] = node.heritageClauses.map(h => h.types.map(t => t.getText(src)).join(',')).join(',');
    let any = false;
    for (const m of node.members) {
      if (!ts.isPropertyDeclaration(m)) continue;
      const name = m.name.getText(src);
      const p = {};
      let optional = !!m.questionToken;
      const tsType = m.type ? m.type.getText(src) : '';
      const each = {};
      for (const d of decos(m)) {
        const e = d.expression; if (!ts.isCallExpression(e)) continue;
        const dn = e.expression.getText(src); let a = e.arguments;
        // `{ each: true }` applies the rule to every array item, not the property itself.
        if (a.length && /each:\s*true/.test(a[a.length - 1].getText(src))) {
          const target = each; a = Array.from(a).slice(0, -1);
          if (dn === 'IsString') target.type = 'string';
          else if (dn === 'Matches') target.pattern = a[0].getText(src).replace(/^\/(.*)\/[a-z]*$/, '$1');
          else if (dn === 'MaxLength') target.maxLength = lit(src, a[0]);
          else if (dn === 'MinLength') target.minLength = lit(src, a[0]);
          else if (dn === 'IsIn') target.enum = lit(src, a[0]);
          else target[`x-vda-${dn}`] = true;
          p.type = 'array';
          continue;
        }
        any = true;
        switch (dn) {
          case 'IsString': p.type = 'string'; break;
          case 'IsBoolean': p.type = 'boolean'; break;
          case 'IsInt': p.type = 'integer'; break;
          case 'IsNumber': p.type = 'number'; break;
          case 'IsArray': p.type = 'array'; break;
          case 'ArrayMaxSize': p.maxItems = lit(src, a[0]); break;
          case 'ArrayMinSize': p.minItems = lit(src, a[0]); break;
          case 'IsUUID': p.type = 'string'; p.format = 'uuid'; break;
          case 'IsISO8601': case 'IsDateString': p.type = 'string'; p.format = 'date-time'; break;
          case 'IsOptional': optional = true; break;
          case 'IsNotEmpty': p.minLength = Math.max(p.minLength || 0, 1); break;
          case 'MinLength': p.minLength = lit(src, a[0]); break;
          case 'MaxLength': p.maxLength = lit(src, a[0]); break;
          case 'Min': p.minimum = lit(src, a[0]); break;
          case 'Max': p.maximum = lit(src, a[0]); break;
          case 'Matches': { const r = a[0].getText(src); p.pattern = r.replace(/^\/(.*)\/[a-z]*$/, '$1'); break; }
          case 'IsIn': { const v = lit(src, a[0]); if (Array.isArray(v)) p.enum = v; else p['x-vda-in'] = v; break; }
          case 'IsEnum': p['x-vda-enum'] = a[0].getText(src); break;
          case 'ValidateNested': case 'Type': p['x-vda-nested'] = (p['x-vda-nested'] || '') + a.map(x => x.getText(src)).join(','); break;
          default: p[`x-vda-${dn}`] = a.map(x => x.getText(src)).join(',') || true;
        }
      }
      if (Object.keys(each).length) { p.type = 'array'; p.items = each; }
      if (/\|\s*null/.test(tsType)) p.nullable = true;
      p['x-vda-ts-type'] = tsType;
      schema.properties[name] = p;
      if (!optional) schema.required.push(name);
    }
    if (any) out[node.name.text] = schema;
  });
}
console.log(JSON.stringify(out, null, 2));
console.error(Object.keys(out).length + ' DTO classes: ' + Object.keys(out).join(', '));
