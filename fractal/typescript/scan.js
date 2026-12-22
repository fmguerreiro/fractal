'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// TypeScript 7 dropped the compiler API used here, so the project's own copy may not work.
function compiler() {
  const homes = [path.join(__dirname, '../..'), path.join(os.homedir(), '.cache/fractal')];
  const entry = homes.map(home => path.join(home, 'node_modules/typescript/lib/typescript.js')).find(fs.existsSync);
  if (!entry) {
    throw new Error('TypeScript compiler missing; run: ' +
      'npm install --prefix ~/.cache/fractal --ignore-scripts typescript@5.9.3');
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

function scan({ root, directory, config, files, snapshot, collectSymbols, linkedFiles = [], excludedDirs = [] }) {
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
  const linked = new Map();
  for (const file of linkedFiles) {
    const key = canonical(path.resolve(root, file));
    if (!indexed.has(key)) linked.set(key, file);
  }
  const sources = linked.size ? [...files, ...linked.values()] : files;
  const aliases = Object.keys(options.paths || {}).map(pattern => pattern.split('*'));
  const isLocal = spec => spec.startsWith('#') || path.isAbsolute(spec) || /^\.{1,2}(?:[/\\]|$)/.test(spec) ||
    aliases.some(([prefix, suffix]) => suffix === undefined ? prefix === spec :
      spec.length >= prefix.length + suffix.length && spec.startsWith(prefix) && spec.endsWith(suffix));
  const diagnostics = [];
  const edges = [];
  const symbols = collectSymbols ? [] : undefined;
  const symlinkTargets = collectSymbols ? new Map() : undefined;
  const excluded = new Set(excludedDirs.map(canonical));
  function symbolTarget(resolved) {
    if (!resolved) return undefined;
    const key = canonical(resolved);
    const direct = indexed.get(key) ?? linked.get(key);
    if (direct) return direct;
    if (!symlinkTargets.has(key)) {
      const relative = path.relative(root, resolved);
      if (path.isAbsolute(relative) || relative.split(path.sep).some(part => part === '..' || excluded.has(canonical(part)))) {
        symlinkTargets.set(key, undefined);
        return undefined;
      }
      const real = canonical(host.realpath(resolved));
      symlinkTargets.set(key, indexed.get(real) ?? linked.get(real));
    }
    return symlinkTargets.get(key);
  }
  let program;
  if (collectSymbols) {
    const bindingOptions = { ...options, allowJs: true, noResolve: true, noLib: true, types: [] };
    const bindingHost = ts.createCompilerHost(bindingOptions, true);
    bindingHost.readFile = host.readFile;
    bindingHost.fileExists = host.fileExists;
    bindingHost.directoryExists = host.directoryExists;
    bindingHost.resolveModuleNameLiterals = (literals, containingFile, _, __, source) =>
      literals.map(literal => {
        const result = resolveModule(source, containingFile, literal);
        const resolved = result.resolvedModule;
        const file = symbolTarget(resolved?.resolvedFileName);
        const real = file && path.resolve(root, file);
        return real && real !== resolved.resolvedFileName
          ? { ...result, resolvedModule: { ...resolved, resolvedFileName: real } }
          : result;
      });
    program = ts.createProgram(sources.map(file => path.resolve(root, file)), bindingOptions, bindingHost);
  }
  const checker = program?.getTypeChecker();

  function resolveModule(source, absolute, literal) {
    const mode = ts.getModeForUsageLocation(source, literal, options);
    return ts.resolveModuleName(literal.text, absolute, options, host, cache, undefined, mode);
  }

  function hasValue(name) {
    const local = checker.getSymbolAtLocation(name);
    if (!local) return true;
    const target = local.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(local) : local;
    return !!(target.flags & ts.SymbolFlags.Value);
  }

  for (const file of sources) {
    const absolute = path.resolve(root, file);
    const source = program?.getSourceFile(absolute) ??
      ts.createSourceFile(absolute, fs.readFileSync(absolute, 'utf8'), ts.ScriptTarget.Latest, true);
    source.impliedNodeFormat = ts.getImpliedNodeFormatForFile(absolute, cache.getPackageJsonInfoCache(), host, options);
    const supported = /\.(?:jsx?|mjs|cjs)$|(?<!\.d)\.tsx?$/.test(file);
    const references = indexed.get(canonical(absolute)) === file ? new Map() : undefined;
    const forwarded = collectSymbols ? new Set() : undefined;
    if (collectSymbols) {
      for (const statement of source.statements) {
        if (ts.isExportDeclaration(statement) && !statement.moduleSpecifier &&
            !statement.isTypeOnly && statement.exportClause && ts.isNamedExports(statement.exportClause)) {
          for (const element of statement.exportClause.elements) {
            if (!element.isTypeOnly) forwarded.add((element.propertyName || element.name).text);
          }
        } else if (ts.isExportAssignment(statement) && ts.isIdentifier(statement.expression)) {
          forwarded.add(statement.expression.text);
        }
      }
    }
    function warn(position, reason) {
      const line = source.getLineAndCharacterOfPosition(position).line + 1;
      diagnostics.push({ file, line, reason });
    }
    function observe(resolved, spec, position, rewriteable, symbolResolved = false) {
      const target = resolved && indexed.get(canonical(path.resolve(resolved)));
      if (target) {
        references.set(target, (references.get(target) ?? true) && supported && rewriteable);
      } else if (!symbolResolved && resolved) {
        const relative = path.relative(root, resolved);
        if ((!relative.startsWith(`..${path.sep}`) && relative !== '..' && !path.isAbsolute(relative) &&
             !relative.split(path.sep).includes('node_modules')) || isLocal(spec)) {
          warn(position, `reference resolves outside the scanned source files: ${spec}`);
        }
      } else if (!resolved && isLocal(spec)) {
        warn(position, `unresolved local reference: ${spec}`);
      }
    }
    function moduleReference(node, literal, rewriteable, symbol) {
      const position = node.getStart(source);
      if (!literal || !ts.isStringLiteralLike(literal)) {
        warn(position, 'nonliteral module reference');
        return;
      }
      const result = resolveModule(source, absolute, literal);
      const resolved = result.resolvedModule?.resolvedFileName;
      const target = symbol ? symbolTarget(resolved) : undefined;
      if (references) observe(resolved, literal.text, position, rewriteable && ts.isStringLiteral(literal), !!target);
      if (symbol && target && !/\.d\.[cm]?ts$/i.test(file) && !/\.d\.[cm]?ts$/i.test(target)) {
        const metadata = symbolFor(node);
        if (metadata) symbols.push({ from: file, to: target, ...metadata });
      }
    }
    function symbolFor(node) {
      if (ts.isImportDeclaration(node)) {
        const clause = node.importClause;
        if (!clause) return { kind: 'opaque' };
        if (clause.isTypeOnly) return undefined;
        const bindings = clause.namedBindings;
        if (bindings && ts.isNamespaceImport(bindings)) return { kind: 'opaque' };
        const hasDefault = clause.name && hasValue(clause.name);
        if (hasDefault && forwarded.has(clause.name.text)) return { kind: 'opaque' };
        const names = hasDefault ? ['default'] : [];
        if (bindings) {
          for (const element of bindings.elements) {
            if (!element.isTypeOnly && hasValue(element.name)) {
              if (forwarded.has(element.name.text)) return { kind: 'opaque' };
              names.push((element.propertyName || element.name).text);
            }
          }
        }
        if (names.length) return { kind: 'import', names };
        return clause.name || bindings?.elements.length ? undefined : { kind: 'opaque' };
      }
      if (ts.isExportDeclaration(node)) {
        if (node.isTypeOnly) return undefined;
        const clause = node.exportClause;
        if (!clause) return { kind: 'opaque-reexport' };
        if (ts.isNamespaceExport(clause)) return { kind: 'reexport', names: [[clause.name.text, null]] };
        const names = clause.elements.filter(element => !element.isTypeOnly && hasValue(element.name))
          .map(element => [element.name.text, (element.propertyName || element.name).text]);
        if (!names.length && clause.elements.length) return undefined;
        return names.length ? { kind: 'reexport', names } : { kind: 'opaque' };
      }
      if (ts.isImportEqualsDeclaration(node) && node.isTypeOnly) return undefined;
      return { kind: 'opaque' };
    }
    function visit(node) {
      if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node) && node.moduleSpecifier) {
        moduleReference(node, node.moduleSpecifier, true, collectSymbols);
      } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
        moduleReference(node, node.moduleReference.expression, false, collectSymbols);
      } else if (ts.isImportTypeNode(node)) {
        moduleReference(node, ts.isLiteralTypeNode(node.argument) ? node.argument.literal : undefined, true);
      } else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
                 ts.isIdentifier(node.expression) && node.expression.text === 'require')) {
        moduleReference(node, node.arguments[0], node.arguments.length === 1,
                        collectSymbols);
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
    if (references) {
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
    }
    visit(source);
    if (references) for (const [to, rewriteable] of references) edges.push({ from: file, to, rewriteable });
  }
  return collectSymbols ? { edges, diagnostics, symbols } : { edges, diagnostics };
}

try {
  process.stdout.write(JSON.stringify(scan(JSON.parse(fs.readFileSync(0, 'utf8')))));
} catch (error) {
  process.stderr.write(String(error.message || error));
  process.exitCode = 1;
}
