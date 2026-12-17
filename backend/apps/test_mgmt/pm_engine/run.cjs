'use strict';
const fs = require('node:fs');
const D = require('./domain.cjs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
try {
  let data;
  if (input.op === 'initialize') {
    data = input.projects.map(({id, name, owner, registeredAt}) =>
      D.assignInitialOwners(D.createProject({name, code: `PRJ-${id}`, lead: owner}, id, registeredAt), owner));
  } else if (input.op === 'dispatch') {
    data = D.dispatch(input.model, input.command, input.actor, input.now, input.newId);
    D.assertData(data);
  } else { throw Error('Unknown engine operation'); }
  process.stdout.write(JSON.stringify({data}));
} catch (err) {
  if (!(err instanceof D.RuleError)) throw err;
  process.stdout.write(JSON.stringify({reason: err.code, message: err.message}));
}
