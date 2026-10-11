#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const coreId = '08b93fde-72a4-5fab-8a06-539aed887e40';
const operatorId = '1f096f4e-d08d-5c16-b79a-24330b340aa6';
const coreToken = process.env.QUOTE_CORE_TOKEN || '';
const operatorToken = process.env.N8N_OPERATOR_TOKEN || '';
if (coreToken.length < 32 || operatorToken.length < 32) {
  console.error('QUOTE_CORE_TOKEN and N8N_OPERATOR_TOKEN must each be at least 32 characters');
  process.exit(2);
}

const temp = mkdtempSync(join(tmpdir(), 'vqd-bootstrap-'));
const credentialsPath = join(temp, 'credentials.json');
const credentials = [
  {
    id: coreId,
    name: 'VQD Bridge Internal',
    type: 'httpHeaderAuth',
    data: { name: 'Authorization', value: `Bearer ${coreToken}` },
  },
  {
    id: operatorId,
    name: 'VQD Operator Header',
    type: 'httpHeaderAuth',
    data: { name: 'X-VQD-Operator-Token', value: operatorToken },
  },
];
writeFileSync(credentialsPath, JSON.stringify(credentials), { mode: 0o600 });
chmodSync(credentialsPath, 0o600);

function run(args) {
  const result = spawnSync('n8n', args, { stdio: 'inherit' });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    const error = new Error(`n8n ${args[0]} failed with exit code ${result.status ?? 1}`);
    error.exitCode = result.status ?? 1;
    throw error;
  }
}

let exitCode = 0;
try {
  run(['import:credentials', `--input=${credentialsPath}`]);
  run(['import:workflow', '--separate', '--input=/workflows']);
  console.log('Imported VQD credentials and 8 inactive workflows.');
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  exitCode = Number.isInteger(error?.exitCode) ? error.exitCode : 1;
} finally {
  rmSync(temp, { recursive: true, force: true });
}
process.exitCode = exitCode;
