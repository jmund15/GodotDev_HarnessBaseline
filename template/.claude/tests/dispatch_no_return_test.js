#!/usr/bin/env node
// Prove dispatch.js's NO-RETURN guard FIRES on a planted dead agent and stays silent on a clean run.
// The first version of this guard tested the [label, null] PAIR for truthiness and could never fire
// (2026-09-08); a guard nobody has seen fire is indistinguishable from one that cannot.
const fs = require('fs'), path = require('path')
const SRC = path.join(__dirname, '..', 'workflows', 'dispatch.js')
const src = fs.readFileSync(SRC, 'utf8')
const a = src.indexOf('const out = Object.fromEntries(results.filter(Boolean))')
if (a < 0) { console.error('CANNOT RUN: the return-assembly block was not found in dispatch.js'); process.exit(2) }
// The recovery route calls the shared findingsPathOf helper, declared above the slice; take its real fenced text.
const helperBegin = src.indexOf('// ENGINE-BLOCK-BEGIN findingsPathOf')
const helperEnd = src.indexOf('// ENGINE-BLOCK-END findingsPathOf')
const helper = helperBegin >= 0 && helperEnd > helperBegin ? src.slice(helperBegin, helperEnd) + '\n' : ''
const block = helper + src.slice(a)

let pass = 0, fail = 0
const ck = (n, c, d) => { if (c) { console.log('  PASS  ' + n); pass++ } else { console.log('  FAIL  ' + n + (d ? '\n        ' + d : '')); fail++ } }

// The block reads jobs/results/spills/spillPath/SPILL_DIR/INLINE_LABELS/log/A/checkerOk from the engine scope.
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const run = async ({ jobs, results, spillDir }) => {
  const logs = []
  const spillPath = (label) => spillDir + '/' + String(label).replace(/[^A-Za-z0-9._-]/g, '_') + '.md'
  const spills = (j) => !!spillDir && !['Explore', 'Plan'].includes(j.agentType)
  const fn = new AsyncFunction('jobs', 'results', 'spills', 'spillPath', 'SPILL_DIR', 'INLINE_LABELS', 'log', 'A', 'checkerOk', block)
  const ret = await fn(jobs, results, spills, spillPath, spillDir || null, [], (s) => logs.push(s), {}, false)
  return { ret, logs }
}
const J = (label, agentType) => ({ label, agentType: agentType || 'general-purpose' })
;(async () => {
console.log('dispatch.js NO-RETURN guard - firing proof')

// clean run, inline contract
let r = await run({ jobs: [J('a'), J('b')], results: [['a', 'ok-a'], ['b', 'ok-b']] })
ck('1a clean inline run carries no noReturn key', !('noReturn' in r.ret), JSON.stringify(r.ret))
ck('1b clean inline run returns the digests as the object', r.ret.a === 'ok-a' && r.ret.b === 'ok-b')
ck('1c nothing logged on a clean run', r.logs.length === 0, JSON.stringify(r.logs))

// PLANTED DEAD AGENT: the engine yields [label, null] for a stalled/dead agent — a truthy pair.
r = await run({ jobs: [J('a'), J('dead')], results: [['a', 'ok-a'], ['dead', null]] })
ck('2a a null result FIRES the guard', !!r.ret.noReturn, JSON.stringify(r.ret))
ck('2b it names exactly the dead label', JSON.stringify(r.ret.noReturn && r.ret.noReturn.labels) === '["dead"]')
ck('2c with no spill file or findings file the route names no file path and no retired command', /^dead -> /.test(r.ret.noReturn && r.ret.noReturn.recover) && !/[\\/]/.test(r.ret.noReturn.recover) && !/salvage_fanout/.test(r.ret.noReturn.recover), r.ret.noReturn && r.ret.noReturn.recover)
ck('2d the live label is untouched beside it', r.ret.a === 'ok-a')
ck('2e NO-RETURN is logged for the narrator too', r.logs.some(l => /^NO-RETURN dead/.test(l)), JSON.stringify(r.logs))

// a label that never came back at all (filtered out entirely) is equally dead
r = await run({ jobs: [J('a'), J('gone')], results: [['a', 'ok-a']] })
ck('3 a label missing from results is flagged', JSON.stringify(r.ret.noReturn && r.ret.noReturn.labels) === '["gone"]')

// spill contract: the route points at the spill file FIRST, and noReturn rides beside digests, never inside
r = await run({ jobs: [J('a'), J('dead')], results: [['a', 'd-a'], ['dead', null]], spillDir: '/tmp/spill' })
ck('4a spill run: noReturn rides beside digests', !!r.ret.noReturn && !!r.ret.digests)
ck('4b spill run: digests carries no noReturn/__noReturn key', !('noReturn' in r.ret.digests) && !('__noReturn' in r.ret.digests))
ck('4c spill run: route names the spill file', /^dead -> \/tmp\/spill\/dead\.md$/.test(r.ret.noReturn.recover), r.ret.noReturn.recover)

// an Explore job has no spill file, so its route names none
r = await run({ jobs: [J('scout', 'Explore')], results: [['scout', null]], spillDir: '/tmp/spill' })
ck('5 a no-write agent type has no spill path in its route', /^scout -> /.test(r.ret.noReturn.recover) && !/\/tmp\/spill/.test(r.ret.noReturn.recover), r.ret.noReturn.recover)

// a review seat (a schema job with a brief) records findings beside its brief: the route names the spill file, then that file
r = await run({ jobs: [Object.assign(J('seat'), { schema: { type: 'object' }, promptPath: '/runs/p/brief_seat.md' })], results: [['seat', null]], spillDir: '/tmp/spill' })
ck('6a a dead review seat names its spill file, then the findings file beside its brief',
  /^seat -> \/tmp\/spill\/seat\.md else \/runs\/p\/brief_seat\.findings\.jsonl\b/.test(r.ret.noReturn.recover), r.ret.noReturn.recover)
r = await run({ jobs: [Object.assign(J('plain'), { promptPath: '/runs/p/brief_plain.md' })], results: [['plain', null]] })
ck('6b a job with no schema names no findings file', !/findings\.jsonl/.test(r.ret.noReturn.recover), r.ret.noReturn.recover)

console.log('\n' + pass + ' pass, ' + fail + ' fail')
process.exit(fail ? 1 : 0)
})()
