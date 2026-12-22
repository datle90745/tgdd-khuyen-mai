// Runs the existing FPT scanner without a console and keeps one local diagnostic log.
import { spawn } from 'node:child_process';
import { openSync, writeSync, closeSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const scraperDir = fileURLToPath(new URL('.', import.meta.url));
const repo = fileURLToPath(new URL('../', import.meta.url));
const logPath = join(tmpdir(), 'gtmvn-fpt-scan.log');
const log = openSync(logPath, 'w');
writeSync(log, `FPT scan started ${new Date().toISOString()}\n`);

const child = spawn(process.execPath, [join(scraperDir, 'scan_fpt_local.mjs'), '--publish'], {
  cwd: repo,
  windowsHide: true,
  stdio: ['ignore', log, log],
});
let finished = false;
function finish(code, detail) {
  if (finished) return;
  finished = true;
  writeSync(log, `FPT scan finished ${new Date().toISOString()}; exit=${code}; ${detail}\n`);
  closeSync(log);
  process.exitCode = code;
}
child.once('error', error => {
  finish(1, `start error=${error.message}`);
});
child.once('exit', (code, signal) => {
  finish(code ?? 1, `signal=${signal || 'none'}`);
});
