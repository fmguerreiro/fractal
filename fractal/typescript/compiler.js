'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// TypeScript 6 is the last version with the compiler API used here, so the project's own copy may not work.
const homes = [path.join(__dirname, '../..'), path.join(os.homedir(), '.cache/fractal')];
const entry = homes.map(home => path.join(home, 'node_modules/typescript/lib/typescript.js')).find(fs.existsSync);
if (!entry) {
  throw new Error('TypeScript compiler missing; run: ' +
    'npm install --prefix ~/.cache/fractal --ignore-scripts typescript@6.0.3');
}
module.exports = require(entry);
