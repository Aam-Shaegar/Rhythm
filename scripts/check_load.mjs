// R.2. Use a disposable local Compose database. Each run creates 1000 accounts.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';

const project = process.argv[2];
if (!project || !/^[a-z0-9][a-z0-9_-]*$/.test(project)) {
  throw new Error('Usage: node scripts/check_load.mjs <disposable-compose-project>');
}
const endpoint = execFileSync('docker', [
  'compose', '-p', project, '-f', 'compose.local.yml', 'port', 'gateway', '80',
], { encoding: 'utf8' }).trim();
assert.equal(endpoint, '127.0.0.1:8088', 'Start the isolated local stack first');

async function api(path, token, body) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = 'Bearer ' + token;
  const response = await fetch('http://127.0.0.1:8088/api/v1' + path, {
    method: body ? 'POST' : 'GET',
    headers,
    body: JSON.stringify(body),
    redirect: 'error',
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new Error(path + ' HTTP ' + response.status);
  return response.json();
}

const due = new Date(Date.now() + 86400000).toISOString();
async function prepareAccount() {
  const username = 'load' + randomUUID().replaceAll('-', '');
  const session = await api('/auth/register', null, {
    username, email: username + '@example.test', password: randomUUID() + 'A1!',
  });
  const token = session.access_token;
  const task = await api('/tasks', token, { title: username, due_at: due });
  return { token, id: task.id };
}

async function checkTasks({ token, id }) {
  const tasks = await api('/tasks', token);
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].id, id);
}

async function checkReport({ token }) {
  const report = await api('/reports/daily?date=' + due.slice(0, 10) + '&time_zone=UTC', token);
  assert.equal(report.total_tasks, 1);
  assert.equal(report.completed_tasks, 0);
}

async function measure(accounts, check, limitMs) {
  const start = performance.now();
  const results = await Promise.allSettled(accounts.map(async account => {
    await check(account);
    return Math.ceil(performance.now() - start);
  }));
  const failures = results.filter(r => r.status === 'rejected');
  const times = results.filter(r => r.status === 'fulfilled').map(r => r.value).sort((a, b) => a - b);
  const p95 = times[Math.ceil(times.length * 0.95) - 1];
  const max = times.at(-1);
  console.log(check.name, { users: accounts.length, failures: failures.length, p95, max, limitMs });
  if (failures.length) console.error(failures[0].reason);
  if (failures.length || max > limitMs) process.exitCode = 1;
}

async function run(group) {
  await measure(group, checkTasks, 2000);
  await measure(group, checkReport, 5000);
}

const accounts = [];
for (const size of [10, 1000]) {
  while (accounts.length < size) {
    const batchSize = Math.min(8, size - accounts.length);
    accounts.push(...await Promise.all(Array.from({ length: batchSize }, prepareAccount)));
  }
  // A.2: same ten readers before and after the database grows.
  console.log('Prepared accounts and tasks:', size);
  const readers = accounts.slice(0, 10);
  await Promise.all(readers.map(checkTasks));
  await Promise.all(readers.map(checkReport));
  await run(readers);
}
await run(accounts);
