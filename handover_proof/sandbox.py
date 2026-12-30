"""Runs a workflow in a clean n8n that has no route to the internet."""
from __future__ import annotations

import datetime
import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from .model import RunResult
from .ownership import P

IMAGE = "n8nio/n8n:2.50.22"
FILES = Path(__file__).parent / "sandbox_files"
N8N_ENV = {
    "NODE_EXTRA_CA_CERTS": "/mock/cert.pem", "N8N_DIAGNOSTICS_ENABLED": "false",
    "N8N_VERSION_NOTIFICATIONS_ENABLED": "false", "N8N_TEMPLATES_ENABLED": "false",
    "N8N_PERSONALIZATION_ENABLED": "false", "EXECUTIONS_DATA_SAVE_ON_SUCCESS": "all",
    "EXECUTIONS_DATA_SAVE_ON_ERROR": "all", "N8N_LOG_LEVEL": "error",
    "N8N_LISTEN_ADDRESS": "0.0.0.0",
}


class SandboxError(RuntimeError):
    """The sandbox itself broke. This says nothing about the workflow."""


def _docker(*args, stdin: str | None = None, check=True, timeout=120) -> str:
    done = subprocess.run(["docker", *args], input=stdin, text=True,
                          capture_output=True, timeout=timeout)
    if check and done.returncode:
        raise SandboxError(f"docker {args[0]} failed: {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout


def _certificate(hosts: list[str], folder: Path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "handover-proof sandbox")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(hours=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))


def _startable(node: dict) -> dict:
    """Adjusts triggers in the sandbox copy so that they can be fired from here."""
    if node["type"] == P + "webhook" and not node.get("webhookId"):
        return {**node, "webhookId": str(uuid.uuid4())}  # without it n8n changes the address
    if node["type"] != P + "scheduleTrigger":
        return node
    # The command line can't fire a schedule, so it is started by hand instead.
    return {**node, "type": P + "manualTrigger", "typeVersion": 1, "parameters": {}}


def _trigger(workflow: dict) -> dict:
    kinds = (P + "webhook", P + "manualTrigger", P + "scheduleTrigger")
    for kind in kinds:
        for node in workflow["nodes"]:
            if node["type"] == kind and not node.get("disabled"):
                return node
    raise SandboxError("No supported trigger. Use a webhook, manual or schedule trigger.")


def run(workflows: list[dict], credentials: list[dict], hosts: list[str], denied: list[str],
        sample_input: dict | None = None, responses: list[dict] | None = None,
        sheet_rows: list | None = None, env: dict[str, str] | None = None) -> RunResult:
    """Run workflows[0]. Only `hosts` resolve, and all of them lead to the mock."""
    tag = "hp-" + uuid.uuid4().hex[:10]
    main = workflows[0]
    trigger = _trigger(main)
    n8n, mock, net = f"{tag}-n8n", f"{tag}-mock", f"{tag}-net"
    harden = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "400"]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        folder.chmod(0o755)
        _certificate(sorted({*hosts, "mock"}), folder)
        (folder / "config.json").write_text(json.dumps({
            "denied": denied, "responses": responses or [],
            "sheetRows": sheet_rows or [["id", "name"], ["1", "sample"]]}))
        for name in ("mock.js", "result.js"):
            (folder / name).write_text((FILES / name).read_text())
        for item in folder.iterdir():
            item.chmod(0o644)
        try:
            _docker("network", "create", "--internal", net)
            aliases = [x for h in {*hosts, "mock"} for x in ("--network-alias", h)]
            _docker("run", "-d", "--name", mock, "--network", net, *aliases, *harden,
                    "--sysctl", "net.ipv4.ip_unprivileged_port_start=0", "--memory", "256m",
                    "-v", f"{folder}:/mock:ro", "--entrypoint", "node", IMAGE, "/mock/mock.js")
            # n8n 2 hides settings from workflows unless told otherwise.
            shown = {**env, "N8N_BLOCK_ENV_ACCESS_IN_NODE": "false"} if env else {}
            settings = [x for k, v in {**shown, **N8N_ENV}.items() for x in ("-e", f"{k}={v}")]
            _docker("run", "-d", "--name", n8n, "--network", net, *harden, "--memory", "2g",
                    *settings, "-v", f"{folder}/cert.pem:/mock/cert.pem:ro",
                    "-v", f"{folder}/result.js:/mock/result.js:ro",
                    "--entrypoint", "sleep", IMAGE, "900")
            return _execute(n8n, mock, main, trigger, workflows, credentials, sample_input)
        finally:
            _docker("rm", "-f", "-v", n8n, mock, check=False)
            _docker("network", "rm", net, check=False)


def _execute(n8n, mock, main, trigger, workflows, credentials, sample_input) -> RunResult:
    clean = [{**w, "active": False, "pinData": {}, "nodes": [_startable(n) for n in w["nodes"]]}
             for w in workflows]
    # Logins travel over stdin so they never touch the host's disk.
    _docker("exec", "-i", n8n, "sh", "-c", "umask 077; cat > /tmp/w.json", stdin=json.dumps(clean))
    _docker("exec", n8n, "n8n", "import:workflow", "--input=/tmp/w.json")
    if credentials:
        _docker("exec", "-i", n8n, "sh", "-c",
                "umask 077; cat > /tmp/c.json; n8n import:credentials --input=/tmp/c.json; "
                "code=$?; rm -f /tmp/c.json; exit $code", stdin=json.dumps(credentials))
    response = None
    if trigger["type"] == P + "webhook":
        refused = ""
        for workflow in reversed(clean):  # linked workflows first, the main one last
            out = _docker("exec", n8n, "sh", "-c", 'n8n publish:workflow --id="$1" 2>&1', "sh",
                          workflow["id"], check=False)
            refused = next((x for x in out.splitlines() if x.startswith("Cannot publish")), "")
        if refused:
            supplied = {c["id"] for c in credentials}
            node = next((n["name"] for n in main["nodes"] for c in n.get("credentials", {}).values()
                         if not isinstance(c, dict) or c.get("id") not in supplied), "")
            return RunResult("error", node, f"n8n refused to turn it on. {refused}")
        _docker("exec", "-d", n8n, "n8n", "start")
        response = _post_webhook(n8n, mock, trigger, sample_input or {})
    else:
        _docker("exec", n8n, "n8n", "execute", f"--id={main['id']}", check=False, timeout=180)

    deadline = time.time() + 60
    while time.time() < deadline:
        out = _docker("exec", n8n, "node", "/mock/result.js", main["id"], check=False).strip()
        if out and out != "null":
            result = json.loads(out.splitlines()[-1])
            log = _docker("exec", mock, "node", "-e",
                          "fetch('http://mock/__log').then(r=>r.text()).then(console.log)")
            return RunResult("success" if result["status"] == "success" else "error",
                             result["node"], result["error"], json.loads(log), response)
        time.sleep(1)
    raise SandboxError("The workflow never finished. It may not have started.")


def _post_webhook(n8n, mock, trigger, payload) -> dict:
    params = trigger["parameters"]
    method = params.get("httpMethod", "GET")
    url = f"http://{n8n}:5678/webhook/{params['path']}"
    script = """
const [url, method, body] = process.argv.slice(1);
(async () => {
  for (let i = 0; i < 45; i++) {
    try {
      const r = await fetch(url, method === 'GET' ? {} :
        { method, body, headers: { 'content-type': 'application/json' } });
      const text = await r.text();
      if (r.status !== 404 && r.status !== 503 && !text.includes('starting up')) {
        console.log(JSON.stringify({ status: r.status, body: text.slice(0, 20000) })); return;
      }
    } catch {}
    await new Promise(r => setTimeout(r, 1000));
  }
  console.error('n8n did not accept the webhook'); process.exit(1);
})()"""
    out = _docker("exec", mock, "node", "-e", script, url, method, json.dumps(payload), timeout=150)
    return json.loads(out)
