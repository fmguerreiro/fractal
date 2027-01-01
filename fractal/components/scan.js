'use strict';

const fs = require('node:fs');
const path = require('node:path').posix;
const ts = require('../typescript/compiler');
const sources = JSON.parse(fs.readFileSync(0, 'utf8'));
const files = new Set(Object.keys(sources));
const extensions = ['.vue', '.svelte', '.astro', '.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs',
  '.d.ts', '.d.mts', '.d.cts'];
const alternatives = new Map([
  ['.js', ['.ts', '.tsx', '.d.ts', '.jsx']],
  ['.jsx', ['.tsx', '.ts', '.d.ts', '.js']],
  ['.mjs', ['.mts', '.d.mts']],
  ['.cjs', ['.cts', '.d.cts']],
]);
const references = [];
const diagnostics = [];

for (const [file, text] of Object.entries(sources)) {
  function warn(pos, reason) {
    diagnostics.push({file, line: text.slice(0, pos).split('\n').length, reason});
  }
  function script(code, offset, jsx) {
    const source = ts.createSourceFile(jsx ? 'source.tsx' : 'source.ts', code, ts.ScriptTarget.Latest, true,
      jsx ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
    for (const error of source.parseDiagnostics) warn(offset + (error.start || 0), ts.flattenDiagnosticMessageText(error.messageText, '\n'));
    const modules = new Set();
    function ref(literal, node) {
      if (literal) modules.add(literal);
      if (!literal || !ts.isStringLiteral(literal)) {
        warn(offset + node.getStart(source), 'nonliteral module reference');
        return;
      }
      const raw = code.slice(literal.getStart(source) + 1, literal.end - 1);
      const spec = literal.text;
      if (raw !== spec) {
        warn(offset + literal.getStart(source), 'escaped module reference');
        return;
      }
      if (!/^\.\.?\//.test(spec)) {
        warn(offset + literal.getStart(source), `unsupported non-relative module reference: ${spec}`);
        return;
      }
      const base = path.normalize(path.join(path.dirname(file), spec));
      const candidates = [[base, 'explicit'],
        ...extensions.map(ext => [base + ext, 'extensionless']),
        ...extensions.map(ext => [path.join(base, 'index' + ext), 'index'])];
      const ext = path.extname(base);
      for (const alternate of alternatives.get(ext) || []) {
        candidates.push([base.slice(0, -ext.length) + alternate, ext]);
      }
      const found = candidates.filter(([candidate]) => files.has(candidate));
      if (found.length !== 1 || /\.d\.[cm]?ts$/.test(found[0][0])) {
        warn(offset + literal.getStart(source), `unresolved or ambiguous local reference: ${spec}`);
        return;
      }
      const start = offset + literal.getStart(source) + 1;
      const end = offset + literal.end - 1;
      references.push({file, target: found[0][0], style: found[0][1], start: Buffer.byteLength(text.slice(0, start)),
        end: Buffer.byteLength(text.slice(0, end))});
    }
    function visit(node) {
      if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node) && node.moduleSpecifier) {
        ref(node.moduleSpecifier, node);
      } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
        ref(node.moduleReference.expression, node);
      } else if (ts.isImportTypeNode(node)) {
        ref(ts.isLiteralTypeNode(node.argument) ? node.argument.literal : null, node);
      } else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
          ts.isIdentifier(node.expression) && node.expression.text === 'require')) {
        if (node.arguments.length !== 1) warn(offset + node.getStart(source), 'unsupported module reference arguments');
        else ref(node.arguments[0], node);
      } else if (ts.isIdentifier(node) && node.text === 'require' &&
          !(ts.isCallExpression(node.parent) && node.parent.expression === node)) {
        warn(offset + node.getStart(source), 'indirect require reference');
      } else if (ts.isMetaProperty(node) && node.keywordToken === ts.SyntaxKind.ImportKeyword ||
                 ts.isNewExpression(node) && ts.isIdentifier(node.expression) &&
                   ['URL', 'Worker', 'SharedWorker'].includes(node.expression.text) ||
                 ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 'fetch' ||
                 ts.isStringLiteralLike(node) && /^\.\.?\//.test(node.text) && !modules.has(node)) {
        warn(offset + node.getStart(source), 'unsupported asset or dynamic module reference');
      }
      ts.forEachChild(node, visit);
    }
    if (source.referencedFiles.length || source.typeReferenceDirectives.length) warn(offset, 'unsupported triple-slash reference');
    visit(source);
  }

  if (!/\.(vue|svelte|astro)$/.test(file)) {
    script(text, 0, /\.[jt]sx$/.test(file));
    continue;
  }
  let markup = text;
  if (file.endsWith('.astro') && markup.startsWith('---') && !/^---(?:\r?\n)/.test(markup)) {
    warn(0, 'invalid Astro frontmatter');
  }
  if (file.endsWith('.astro') && /^---(?:\r?\n)/.test(markup)) {
    const end = /^---\s*$/gm;
    end.lastIndex = markup.indexOf('\n') + 1;
    const close = end.exec(markup);
    if (!close) { warn(0, 'unterminated Astro frontmatter'); continue; }
    const start = markup.indexOf('\n') + 1;
    script(text.slice(start, close.index), start, false);
    markup = text.slice(0, close.index + close[0].length).replace(/[^\n]/g, ' ') + text.slice(close.index + close[0].length);
  }
  // Consume whole blocks so comment markers in script strings or CSS stay in their language.
  const blocks = /<!--[\s\S]*?-->|<(script|style)\b([^>]*)>([\s\S]*?)<\/\1\s*>/gi;
  const unsupportedMarkup = /<\/?(?:script|style)\b|\b(?:src|href|poster|srcset|style)\s*=|\burl\s*\(|@import\b|\b(?:import|require)\s*\(|\bnew\s+URL\s*\(|\.\.\.[\w$]|\bv-bind\s*=/i;
  let match;
  while ((match = blocks.exec(markup))) {
    const [whole, kind, attrs, source] = match;
    if (!kind) {
      // A quoted attribute can contain an opener that pairs with an unrelated closer.
      if (unsupportedMarkup.test(whole)) warn(match.index, 'ambiguous HTML comment around a possible reference');
      continue;
    }
    const body = match.index + whole.indexOf('>') + 1;
    if (kind.toLowerCase() === 'script') {
      const remaining = attrs.replace(/\bcontext\s*=\s*['"]module['"]|\blang\s*=\s*(?:['"](?:ts|js)['"]|(?:ts|js)\b)|\b(?:setup|module)\b/gi, '').trim();
      if (remaining) {
        warn(match.index, 'unsupported component script attributes');
      } else {
        script(source, body, false);
      }
    } else {
      const remaining = attrs.replace(/is:global\b|\b(?:scoped|global)\b|\blang\s*=\s*(?:['"]css['"]|css\b)/gi, '').trim();
      if (remaining || /@(?:import|use|forward|require|plugin)\b|\b(?:url|image-set)\s*\(/i.test(source)) {
        warn(body, 'unsupported style asset reference');
      }
    }
  }
  const rest = markup.replace(blocks, match => match.replace(/[^\n]/g, ' '));
  if (rest.includes('<!--')) warn(rest.indexOf('<!--'), 'unterminated HTML comment');
  const unsupported = unsupportedMarkup.exec(rest);
  if (unsupported) warn(unsupported.index, 'unsupported component markup or asset reference');
}
process.stdout.write(JSON.stringify({references, diagnostics}));
