#!/usr/bin/env node
// Open-loop HTTP client for the PHPix table diagnostic; no npm dependencies.
const fs = require('node:fs');
const http = require('node:http');
const { performance } = require('node:perf_hooks');

const [outPath, portText, rateText, secondsText, ...names] = process.argv.slice(2);
if (!outPath || !portText || !rateText || !secondsText || !names.length) {
  throw new Error('usage: tablemax_client.js OUT.csv PORT RATE_PER_ROUTER SECONDS ROUTER...');
}
const port = Number(portText), rate = Number(rateText), seconds = Number(secondsText);
const planned = rate * seconds * names.length;
const interval = 1000 / rate;
const maxSockets = Number(process.env.TABLEMAX_MAX_SOCKETS || 4096);
const agent = new http.Agent({ keepAlive: true, maxSockets });
const origin = performance.now() + 100;
const rows = [];
let sequence = 0;
let finished = 0;
let closed = false;
let agentQueuePeak = 0;

function quantile(values, fraction) {
  values.sort((a, b) => a - b);
  return values[Math.min(values.length - 1, Math.floor(fraction * values.length))] / 1000;
}

function complete() {
  if (closed || sequence < rate * seconds || finished < planned) return;
  closed = true;
  clearInterval(ticker);
  agent.destroy();
  const csv = ['sequence,router,deadline_ms,started_ms,ended_ms,status,instance,ok,error'];
  for (const row of rows) csv.push(row.map(value => String(value).replaceAll(',', ';')).join(','));
  fs.writeFileSync(outPath, csv.join('\n') + '\n');
  const latency = rows.map(row => row[4] - row[2]);
  const queue = rows.map(row => row[3] - row[2]);
  const service = rows.map(row => row[4] - row[3]);
  const elapsed = (Math.max(...rows.map(row => row[4])) - origin) / 1000;
  process.stdout.write(JSON.stringify({
    planned, completed: rows.length, correct: rows.filter(row => row[7] === 1).length,
    max_sockets: maxSockets,
    total_elapsed_s: elapsed, throughput_rps: rows.length / elapsed,
    p50_s: quantile(latency, 0.50), p95_s: quantile(latency, 0.95),
    p99_s: quantile(latency, 0.99), max_s: Math.max(...latency) / 1000,
    client_queue_p99_s: quantile(queue, 0.99),
    agent_queue_peak: agentQueuePeak,
    service_p95_s: quantile(service, 0.95), service_p99_s: quantile(service, 0.99),
  }) + '\n');
}

function submit(name, seq, target) {
  const started = performance.now();
  let done = false;
  function record(status, instance, ok, error) {
    if (done) return;
    done = true;
    const ended = performance.now();
    rows.push([seq, name, target.toFixed(3), started.toFixed(3), ended.toFixed(3),
      status, instance || '', Number(ok), error || '']);
    finished++;
    complete();
  }
  const req = http.request({
    hostname: '127.0.0.1', port, path: `/?bench=${seq}`, method: 'GET', agent,
    headers: { Host: `${name}.edge.localhost`, 'Cache-Control': 'no-cache' },
  }, response => {
    const chunks = [];
    response.on('data', chunk => chunks.push(chunk));
    response.on('end', () => {
      const body = Buffer.concat(chunks).toString('utf8');
      const ok = response.statusCode === 200 && body.includes('PHP code tester Sandbox Online')
        && body.includes('PHP Version\t=>\t8.4.') && body.includes('Random number');
      record(response.statusCode, response.headers['x-edge-instance-id'], ok, ok ? '' : 'wrong status or body');
    });
    response.on('error', error => record(0, '', false, String(error).slice(0, 160)));
  });
  req.setTimeout(5000, () => req.destroy(new Error('timeout')));
  req.on('error', error => record(0, '', false, String(error).slice(0, 160)));
  req.end();
}

const ticker = setInterval(() => {
  const now = performance.now();
  while (sequence < rate * seconds && origin + sequence * interval <= now) {
    const target = origin + sequence * interval;
    for (const name of names) submit(name, sequence, target);
    sequence++;
  }
  agentQueuePeak = Math.max(agentQueuePeak,
    Object.values(agent.requests).reduce((total, pending) => total + pending.length, 0));
  complete();
}, 1);
