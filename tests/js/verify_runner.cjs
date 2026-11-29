// Run the browser verifier (src/ulysses/service/static/verify/verify-core.js) under Node.
// tests/test_verify_page.py calls it and compares its lines with the Python verifier's.
//
//   node tests/js/verify_runner.cjs [--engine pure|webcrypto] [--expect-hash H] [--trust-key NAME=KEY] bundle.json...
//   node tests/js/verify_runner.cjs --jobs jobs.json
//
// Prints one JSON object per line: {"path", "engine", "lines", "summary", "code", "badge"}. With --jobs, the file is
// a list of {"text": <bundle JSON text>, "engine", "expectHash", "trustedKeys"}, and one line is printed per job.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const core = path.resolve(__dirname, "..", "..", "src", "ulysses", "service", "static", "verify", "verify-core.js");
vm.runInThisContext(fs.readFileSync(core, "utf8"), { filename: core });
const V = globalThis.UlyssesVerify;

async function one(text, opts) {
  let lines, summary, code, badge = null;
  try {
    const bundle = V.parseJSON(text);
    const checks = await V.verifyBundle(bundle, opts);
    lines = checks.map(V.line);
    [summary, code] = V.summary(checks);
    try { badge = V.badgeSvg(V.badgeFields(bundle)); } catch (e) { badge = null; }
  } catch (e) {
    lines = [`ERROR ${(e && e.stack) || e}`]; summary = "ERROR"; code = 3;
  }
  const engine = opts.engine || ((await V.webcryptoAvailable()) ? "webcrypto" : "pure");
  return { engine, lines, summary, code, badge };
}

async function main() {
  const args = process.argv.slice(2);
  if (args[0] === "--jobs") {
    for (const job of JSON.parse(fs.readFileSync(args[1], "utf8"))) {
      process.stdout.write(JSON.stringify(await one(job.text, job)) + "\n");
    }
    return;
  }
  const opts = { trustedKeys: {} };
  const files = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--engine") opts.engine = args[++i];
    else if (args[i] === "--expect-hash") opts.expectHash = args[++i];
    else if (args[i] === "--trust-key") { const [n, ...k] = args[++i].split("="); opts.trustedKeys[n] = k.join("="); }
    else files.push(args[i]);
  }
  for (const f of files) {
    process.stdout.write(JSON.stringify({ path: f, ...(await one(fs.readFileSync(f, "utf8"), opts)) }) + "\n");
  }
}
main().catch((e) => { console.error((e && e.stack) || e); process.exit(3); });
