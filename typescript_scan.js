'use strict';

const fs = require('node:fs');
const path = require('node:path');

function compiler() {
  let entry;
  try {
    entry = require.resolve(path.join(__dirname, 'node_modules/typescript/lib/typescript.js'));
  } catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND') throw error;
    throw new Error('TypeScript compiler missing; run npm ci --ignore-scripts in the Fractal checkout');
  }
  return require(entry);
}

function projectHost(sys, root) {
  function inside(file) {
    const relative = path.relative(root, file);
    return relative !== '..' && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
  }
  return {
    useCaseSensitiveFileNames: sys.useCaseSensitiveFileNames,
    fileExists: file => inside(file) && sys.fileExists(file),
    directoryExists: directory => inside(directory) && sys.directoryExists(directory),
    readFile: file => inside(file) ? sys.readFile(file) : undefined,
    realpath: file => inside(file) ? sys.realpath(file) : file,
    readDirectory: () => [], // The scanner uses its own source inventory.
  };
}

function scan({ root, directory, config, files, snapshot }) {
  const ts = compiler();
  const host = snapshot ? projectHost(ts.sys, root) : ts.sys;
  const message = diagnostic => ts.flattenDiagnosticMessageText(diagnostic.messageText, '\n');
  const loaded = config ? ts.readConfigFile(config, host.readFile) : { config: {} };
  if (loaded.error) throw new Error(message(loaded.error));
  const parsed = ts.parseJsonConfigFileContent(loaded.config, host, directory, undefined, config ?? undefined);
  const errors = parsed.errors.filter(diagnostic => diagnostic.code !== 18003);
  if (errors.length) throw new Error(errors.map(message).join('\n'));
  const options = parsed.options;
  const canonical = host.useCaseSensitiveFileNames ? name => name : name => name.toLowerCase();
  const cache = ts.createModuleResolutionCache(directory, canonical, options);
  const typeCache = ts.createTypeReferenceDirectiveResolutionCache(directory, canonical, options, cache.getPackageJsonInfoCache());
  const indexed = new Map(files.map(file => [canonical(path.resolve(root, file)), file]));
  const aliases = Object.keys(options.paths || {}).map(pattern => pattern.split('*'));
  const isLocal = spec => spec.startsWith('#') || path.isAbsolute(spec) || /^\.{1,2}(?:[/\\]|$)/.test(spec) ||
    aliases.some(([prefix, suffix]) => suffix === undefined ? prefix === spec :
      spec.length >= prefix.length + suffix.length && spec.startsWith(prefix) && spec.endsWith(suffix));
  const diagnostics = [];
  const edges = [];

  for (const file of files) {
    const absolute = path.resolve(root, file);
    const text = fs.readFileSync(absolute, 'utf8');
    const source = ts.createSourceFile(absolute, text, ts.ScriptTarget.Latest, true);
    source.impliedNodeFormat = ts.getImpliedNodeFormatForFile(absolute, cache.getPackageJsonInfoCache(), host, options);
    const supported = /\.(?:jsx?|mjs|cjs)$|(?<!\.d)\.tsx?$/.test(file);
    const references = new Map();
    function warn(position, reason) {
      const line = source.getLineAndCharacterOfPosition(position).line + 1;
      diagnostics.push({ file, line, reason });
    }
    function observe(resolved, spec, position, rewriteable) {
      const target = resolved && indexed.get(canonical(path.resolve(resolved)));
      if (target) {
        references.set(target, (references.get(target) ?? true) && supported && rewriteable);
      } else if (resolved) {
        const relative = path.relative(root, resolved);
        if ((!relative.startsWith(`..${path.sep}`) && relative !== '..' && !path.isAbsolute(relative) &&
             !relative.split(path.sep).includes('node_modules')) || isLocal(spec)) {
          warn(position, `reference resolves outside the scanned source files: ${spec}`);
        }
      } else if (isLocal(spec)) {
        warn(position, `unresolved local reference: ${spec}`);
      }
    }
    function moduleReference(node, literal, rewriteable) {
      const position = node.getStart(source);
      if (!literal || !ts.isStringLiteralLike(literal)) {
        warn(position, 'nonliteral module reference');
        return;
      }
      const mode = ts.getModeForUsageLocation(source, literal, options);
      const result = ts.resolveModuleName(literal.text, absolute, options, host, cache, undefined, mode);
      observe(result.resolvedModule?.resolvedFileName, literal.text, position,
              rewriteable && ts.isStringLiteral(literal));
    }
    function visit(node) {
      if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node) && node.moduleSpecifier) {
        moduleReference(node, node.moduleSpecifier, true);
      } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
        moduleReference(node, node.moduleReference.expression, false);
      } else if (ts.isImportTypeNode(node)) {
        moduleReference(node, ts.isLiteralTypeNode(node.argument) ? node.argument.literal : undefined, true);
      } else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
                 ts.isIdentifier(node.expression) && node.expression.text === 'require')) {
        moduleReference(node, node.arguments[0], node.arguments.length === 1);
      } else if (ts.isIdentifier(node) && node.text === 'require' &&
                 !(ts.isCallExpression(node.parent) && node.parent.expression === node)) {
        if (ts.isPropertyAccessExpression(node.parent) && node.parent.expression === node &&
            node.parent.name.text === 'resolve' && ts.isCallExpression(node.parent.parent) &&
            node.parent.parent.expression === node.parent) {
          moduleReference(node.parent.parent, node.parent.parent.arguments[0], false);
        } else {
          warn(node.getStart(source), 'indirect require reference');
        }
      }
      ts.forEachChild(node, visit);
    }
    for (const diagnostic of source.parseDiagnostics) warn(diagnostic.start ?? 0, message(diagnostic));
    for (const reference of source.referencedFiles) {
      const target = path.resolve(path.dirname(absolute), reference.fileName);
      if (host.fileExists(target)) observe(target, reference.fileName, reference.pos, false);
      else warn(reference.pos, `unresolved triple-slash path: ${reference.fileName}`);
    }
    for (const reference of source.typeReferenceDirectives) {
      const result = ts.resolveTypeReferenceDirective(reference.fileName, absolute, options, host,
                                                      undefined, typeCache, reference.resolutionMode);
      observe(result.resolvedTypeReferenceDirective?.resolvedFileName, reference.fileName, reference.pos, false);
    }
    visit(source);
    for (const [to, rewriteable] of references) edges.push({ from: file, to, rewriteable });
  }
  return { edges, diagnostics };
}

try {
  process.stdout.write(JSON.stringify(scan(JSON.parse(fs.readFileSync(0, 'utf8')))));
} catch (error) {
  process.stderr.write(String(error.message || error));
  process.exitCode = 1;
}
