// Prints the outcome of the newest finished run of one workflow.
const { DatabaseSync } = require('node:sqlite');
const db = new DatabaseSync('/home/node/.n8n/database.sqlite', { readOnly: true });
const row = db.prepare(`select e.id, e.status, d.data from execution_entity e
  left join execution_data d on d.executionId = e.id
  where e.workflowId = ? and e.status not in ('new','running','waiting')
  order by e.id desc limit 1`).get(process.argv[2]);
if (!row) { console.log('null'); process.exit(); }
let error = '', node = '';
if (row.data) {
  const pool = JSON.parse(row.data);          // n8n stores runs in "flatted" form
  const at = v => (typeof v === 'string' ? pool[Number(v)] : v);
  const result = at(at(pool[0]).resultData) || {};
  node = at(result.lastNodeExecuted) || '';
  const err = at(result.error);
  if (err) {
    error = [at(err.message), at(err.description)].filter(x => typeof x === 'string').join(' | ');
    const errNode = at(err.node);
    if (errNode && at(errNode.name)) node = at(errNode.name);
  }
}
console.log(JSON.stringify({ status: row.status, node, error }));
