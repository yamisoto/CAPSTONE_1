// Stands in for the outside world. Records every request, never forwards one.
const fs = require('fs'), http = require('http'), https = require('https');
const cfg = JSON.parse(fs.readFileSync('/mock/config.json'));
const log = [];
function reply(host, method, path, body) {
  for (const r of cfg.responses)
    if (r.host === host && path.startsWith(r.path || '/') && (!r.method || r.method === method))
      return [r.status || 200, r.body ?? {}];
  if (cfg.denied.some(id => path.includes(id) || body.includes(id)))
    return host === 'slack.com' ? [200, { ok: false, error: 'channel_not_found' }]
      : [403, { error: { code: 403, message: 'The caller does not have permission', status: 'PERMISSION_DENIED' } }];
  if (host === 'oauth2.googleapis.com')
    return [200, { access_token: 'sandbox-token', token_type: 'Bearer', expires_in: 3600 }];
  if (host === 'slack.com')
    return [200, { ok: true, channel: 'C0', ts: '1.0', message: { text: 'mocked' } }];
  if (host === 'sheets.googleapis.com') {
    if (path.includes('/values/')) return [200, { range: 'A1:Z1000', majorDimension: 'ROWS', values: cfg.sheetRows }];
    return [200, { spreadsheetId: 'mock', sheets: [{ properties: { sheetId: 0, title: 'Sheet1' } }] }];
  }
  return [200, { ok: true }];
}
function handle(req, res) {
  let body = '';
  req.on('data', c => (body += c));
  req.on('end', () => {
    const host = (req.headers.host || '').split(':')[0];
    if (host === 'mock' && req.url === '/__log') return res.end(JSON.stringify(log));
    const [status, out] = reply(host, req.method, req.url, body);
    log.push({ host, method: req.method, path: req.url, body: body.slice(0, 4000), status });
    res.writeHead(status, { 'content-type': 'application/json' });
    res.end(JSON.stringify(out));
  });
}
http.createServer(handle).listen(80);
https.createServer({ key: fs.readFileSync('/mock/key.pem'), cert: fs.readFileSync('/mock/cert.pem') }, handle).listen(443);
