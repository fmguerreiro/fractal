'use strict';

const fs = require('fs');
const path = require('path');

try {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  const root = input.root;
  const ts = require(path.join(root, 'node_modules', 'typescript'));
  const configPath = ts.findConfigFile(root, ts.sys.fileExists, 'tsconfig.json');
  if (!configPath) throw new Error('tsconfig.json not found');
  const config = ts.readConfigFile(configPath, ts.sys.readFile);
  if (config.error) throw new Error(ts.flattenDiagnosticMessageText(config.error.messageText, '\n'));
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, path.dirname(configPath));
  if (parsed.errors.length) throw new Error(parsed.errors.map(e => ts.flattenDiagnosticMessageText(e.messageText, '\n')).join('\n'));
  const options = parsed.options;
  const entries = input.files;
  const oldPaths = new Map(entries.map(f => [path.resolve(root, f.path), f.id]));
  const newPaths = new Map(entries.map(f => [path.resolve(root, f.destination), f.id]));
  const oldById = new Map(entries.map(f => [f.id, path.resolve(root, f.path)]));
  const newById = new Map(entries.map(f => [f.id, path.resolve(root, f.destination)]));
  const normalized = p => path.resolve(p);
  const host = {
    ...ts.sys,
    fileExists: p => {
      p = normalized(p);
      if (newPaths.has(p)) return true;
      if (oldPaths.has(p)) return false;
      return ts.sys.fileExists(p);
    },
    readFile: p => {
      p = normalized(p);
      if (newPaths.has(p)) return ts.sys.readFile(oldById.get(newPaths.get(p)));
      if (oldPaths.has(p)) return undefined;
      return ts.sys.readFile(p);
    },
    directoryExists: p => {
      p = normalized(p);
      return [...newPaths.keys()].some(f => f.startsWith(p + path.sep)) || ts.sys.directoryExists(p);
    },
    realpath: p => normalized(p),
  };
  const resolve = (specifier, from, virtual) => {
    const r = ts.resolveModuleName(specifier, from, options, virtual ? host : ts.sys).resolvedModule;
    return r && normalized(r.resolvedFileName);
  };
  const ambiguous = (resolved, specifier, virtual) => {
    if (/\.(?:tsx?|mts|cts|jsx?|mjs|cjs)$/.test(specifier)) return false;
    const base = resolved.replace(/(?:\/index)?\.(?:tsx?|mts|cts|jsx?|mjs|cjs)$/, '');
    const exists = virtual ? host.fileExists : ts.sys.fileExists;
    return ['.ts', '.tsx', '.js', '.jsx', '/index.ts', '/index.tsx', '/index.js', '/index.jsx']
      .map(suffix => base + suffix).filter(exists).length > 1;
  };
  const relative = (from, target, specifier) => {
    let targetName = target;
    const explicit = /\.(?:tsx?|mts|cts|jsx?|mjs|cjs)$/.test(specifier);
    if (!explicit) targetName = targetName.replace(/(?:\/index)?\.(?:tsx?|mts|cts|jsx?|mjs|cjs)$/, '');
    else if (/\.jsx?$/.test(specifier)) targetName = targetName.replace(/\.(?:tsx?|mts|cts)$/, path.extname(specifier));
    let s = path.relative(path.dirname(from), targetName).split(path.sep).join('/');
    if (!s.startsWith('.')) s = './' + s;
    return s;
  };
  const observed = [];
  const output = {};
  for (const file of entries) {
    const original = oldById.get(file.id);
    const destination = newById.get(file.id);
    const text = fs.readFileSync(original, 'utf8');
    const sf = ts.createSourceFile(original, text, ts.ScriptTarget.Latest, true, original.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
    if (sf.parseDiagnostics.length) throw new Error(`invalid TypeScript syntax: ${file.path}: ${sf.parseDiagnostics.map(e => ts.flattenDiagnosticMessageText(e.messageText, '\n')).join('; ')}`);
    if (sf.referencedFiles.length || sf.typeReferenceDirectives.length || sf.libReferenceDirectives.length) {
      throw new Error(`unsupported triple-slash reference: ${file.path}`);
    }
    const edits = [];
    function check(node, literal) {
      if (!literal || !ts.isStringLiteral(literal)) throw new Error(`unsupported nonliteral import: ${file.path}`);
      const spec = literal.text;
      const resolved = resolve(spec, original, false);
      const targetId = resolved && oldPaths.get(resolved);
      const local = spec.startsWith('.') || spec.startsWith('/') || (options.paths && Object.keys(options.paths).some(pattern => {
        const [prefix, suffix] = pattern.split('*');
        return pattern.includes('*') ? spec.startsWith(prefix) && spec.endsWith(suffix) : spec === pattern;
      }));
      if (!targetId) {
        if (local || !resolved) throw new Error(`unindexed or unresolved import: ${file.path}: ${spec}`);
        if (resolve(spec, destination, true) !== resolved) throw new Error(`external import changes resolution: ${file.path}: ${spec}`);
        return;
      }
      if (ambiguous(resolved, spec, false)) throw new Error(`ambiguous import: ${file.path}: ${spec}`);
      observed.push([file.id, targetId]);
      const target = newById.get(targetId);
      if (resolve(spec, destination, true) === target && !ambiguous(target, spec, true)) return;
      const replacement = relative(destination, target, spec);
      if (/[\\'\"\r\n]/.test(replacement) || resolve(replacement, destination, true) !== target || ambiguous(target, replacement, true)) throw new Error(`ambiguous or unresolvable rewritten import: ${file.path}: ${spec}`);
      const raw = literal.getText(sf);
      if (raw[0] !== "'" && raw[0] !== '"') throw new Error(`unsupported import literal: ${file.path}`);
      edits.push([literal.getStart(sf) + 1, literal.end - 1, replacement]);
    }
    function visit(node) {
      if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node) && node.moduleSpecifier) check(node, node.moduleSpecifier);
      else if (ts.isImportEqualsDeclaration(node)) throw new Error(`unsupported import equals: ${file.path}`);
      else if (ts.isIdentifier(node) && node.text === 'require' &&
               !(ts.isCallExpression(node.parent) && node.parent.expression === node)) {
        throw new Error(`unsupported require reference: ${file.path}`);
      }
      else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword || ts.isIdentifier(node.expression) && node.expression.text === 'require')) {
        if (node.arguments.length !== 1) throw new Error(`unsupported import arguments: ${file.path}`);
        check(node, node.arguments[0]);
      } else if (ts.isImportTypeNode(node)) {
        if (!ts.isLiteralTypeNode(node.argument)) throw new Error(`unsupported import type: ${file.path}`);
        check(node, node.argument.literal);
      } else if (ts.isModuleDeclaration(node) && ts.isStringLiteral(node.name)) {
        throw new Error(`unsupported module declaration: ${file.path}`);
      }
      ts.forEachChild(node, visit);
    }
    visit(sf);
    let result = text;
    for (const [start, end, value] of edits.sort((a, b) => b[0] - a[0])) result = result.slice(0, start) + value + result.slice(end);
    output[file.id] = result;
  }
  process.stdout.write(JSON.stringify({ observed, output }));
} catch (error) {
  process.stderr.write(String(error && error.message || error));
  process.exitCode = 1;
}
