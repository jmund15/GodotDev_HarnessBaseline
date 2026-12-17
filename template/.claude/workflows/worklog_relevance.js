export const meta = {
  name: 'worklog-relevance',
  description: 'Check worklog overlap',
  whenToUse: 'When production scope first becomes nameable in a session',
  phases: [{ title: 'Relevance', detail: 'one agent judges backlog overlap against the stated scope' }],
}
// Titles and provenance close against canonical evidence before consumption.
// Args: {scope, model, effort, tier, kind, checker: {model, effort}, domains?, promptPath?, justification?}. model and effort
// pin the relevance agent and are required; checker pins the closeCheck verifier this engine always starts. Both are
// validated before any agent starts. No engine supplies a default pin.

// Platform contract: args may arrive as a JSON string or an already-parsed value. A bare non-JSON
// string (the natural "just hand it the scope" call) is a caller mistake, but an uncaught
// SyntaxError names neither this workflow nor the expected shape, so the caller cannot self-correct
// and retries the same way. Catch it and fall through to the shape error below, carrying the raw
// string as the scope so the message names only what is actually still missing.
// ENGINE-BLOCK-BEGIN A
let A
// ENGINE-BLOCK-END A
try {
  A = (typeof args === 'string') ? JSON.parse(args) : (args ?? {})
} catch {
  A = { scope: args }
}

// KIND PROFILE. The call names one `kind` for every child it spawns;
// hooks/workflow_provider_guard.py resolves that row of guards/tool_profiles.json into args.__kindProfile. Each
// child runs as the row's generated agent type, whose `tools` frontmatter is the whole inventory, so a recorded
// entry is `agent-type`; the runtime restricts no per-child MCP server, so effectiveMcp is the row's list.
// ENGINE-BLOCK-BEGIN KP
const KP = (A.__kindProfile && typeof A.__kindProfile === 'object') ? A.__kindProfile : null
// ENGINE-BLOCK-END KP
if (typeof A.kind !== 'string' || !A.kind.trim() || !KP || KP.kind !== A.kind || !KP.agentType) {
  return { error: 'worklog-relevance: args.kind is required (a kind row of guards/tool_profiles.json), resolved by hooks/workflow_provider_guard.py into args.__kindProfile. The relevance delegate runs as that kind.' }
}
// ENGINE-BLOCK-BEGIN KP_RECORD
const KP_RECORD = Object.assign({}, KP, { enforcement: 'agent-type', effectiveMcp: (KP.mcpServers || []).join(', ') })
// ENGINE-BLOCK-END KP_RECORD
// EVIDENCE-SSOT-BEGIN
const EVIDENCE_SCHEMA = {
  "description": "The evidence contract's machine twin (reference/evidence_contract.md owns the semantics; tools/verify_claims.py is the one executable implementation). A claim's `evidence` is a list of items, each exactly one of four kinds, one item per source: never several sources joined in one string, never a re-rendered structure, never a `memory:` prefix. Every key here is a standard JSON Schema keyword, so the CLI's strict validator accepts it.",
  "type": "array",
  "items": {
    "oneOf": [
      {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "file",
          "quote"
        ],
        "description": "A quote from a local file. VERIFIED when the quote (case-folded, in-order `...` gaps allowed, a leading `path:N:` or `N:` grep prefix stripped) occurs in the file; UNVERIFIED when the file is readable and lacks it or does not exist; UNCHECKED when the file cannot be read.",
        "properties": {
          "file": {
            "type": "string",
            "description": "repository-relative or absolute path, optionally with :N or :N-M; the line range is reported, never decisive"
          },
          "quote": {
            "type": "string",
            "description": "the file's raw bytes, copied verbatim; one source per item"
          }
        }
      },
      {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "command",
          "output"
        ],
        "description": "The stdout of a read-only git command from the allow-list (git grep, ls-files, ls-tree, log, show, branch, check-ignore, cat-file, rev-parse, diff --stat or --name-only, status --short), run without a shell from the repository root. VERIFIED when stdout holds the output, or when output is empty, stdout is empty and every pathspec the command names matches a tracked path. Any other command, a shell metacharacter, an unlisted flag or a timeout is UNCHECKED. One leading `git -C <dir>` (an existing repository-relative directory, where the command then runs) and `check-ignore --no-index` are allowed.",
        "properties": {
          "command": {
            "type": "string",
            "description": "one git command, no pipe, redirect or substitution"
          },
          "output": {
            "type": "string",
            "description": "a verbatim run of the command's stdout, or the empty string for an absent claim"
          }
        }
      },
      {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "owner"
        ],
        "description": "The owner's verbatim words. VERIFIED when an owner turn of the session transcript holds them (an AskUserQuestion answer is an owner turn when the item also carries its `question`; a runtime envelope is not), or when a row of the named task record holds them and still resolves. A delegate-recorded, missing or unresolved row, or an unreadable transcript, is UNCHECKED.",
        "properties": {
          "owner": {
            "type": "string",
            "description": "the owner's words, verbatim"
          },
          "question": {
            "type": "string",
            "description": "the AskUserQuestion question the owner answered; required when the quote is a picked option label"
          },
          "task": {
            "type": "string",
            "description": "a task record id whose condition rows may hold the words when this session's transcript does not"
          }
        }
      },
      {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "url",
          "quote"
        ],
        "description": "A quote from an external page. A fetched artifact (fetch_source.sh manifest) is checked like a file; without one the item is UNCHECKED.",
        "properties": {
          "url": {
            "type": "string",
            "description": "the page the quote was read from"
          },
          "quote": {
            "type": "string",
            "description": "verbatim from the fetched bytes"
          },
          "artifact": {
            "type": "string",
            "description": "local path of the fetched bytes"
          }
        }
      }
    ]
  }
}
const EVIDENCE_RULES = "The evidence contract's machine twin (reference/evidence_contract.md owns the semantics; tools/verify_claims.py is the one executable implementation). A claim's `evidence` is a list of items, each exactly one of four kinds, one item per source: never several sources joined in one string, never a re-rendered structure, never a `memory:` prefix. Every key here is a standard JSON Schema keyword, so the CLI's strict validator accepts it."
// EVIDENCE-SSOT-END

// CLOSE-CHECK-BEGIN
// ENGINE-BLOCK-BEGIN repoRootOf
function repoRootOf(a) {
  const root = a && typeof a.__repoRoot === 'string' ? a.__repoRoot.trim().replace(/\\/g, '/').replace(/\/+$/, '') : ''
  return /^([A-Za-z]:)?\//.test(root) ? root : ''
}
// ENGINE-BLOCK-END repoRootOf
// ENGINE-BLOCK-BEGIN rootedPath
function rootedPath(a, p) {
  const root = repoRootOf(a)
  return root && typeof p === 'string' && !/^([A-Za-z]:)?[\\/]/.test(p) ? root + '/' + p.replace(/^\.\//, '') : p
}
// ENGINE-BLOCK-END rootedPath
// ENGINE-BLOCK-BEGIN cdRootPrefix
function cdRootPrefix(a) {
  const root = repoRootOf(a)
  return root ? "cd '" + root.replace(/'/g, "'\"'\"'") + "' && " : ''
}
// ENGINE-BLOCK-END cdRootPrefix
// ENGINE-BLOCK-BEGIN VERDICTS
const VERDICTS = ['VERIFIED', 'UNVERIFIED', 'UNCHECKED']
// ENGINE-BLOCK-END VERDICTS
// ENGINE-BLOCK-BEGIN applyVerdicts
const applyVerdicts = (items, verdicts, keyOf) => items.map(item => {
  const supplied = verdicts[keyOf(item)]
  const verdict = VERDICTS.includes(supplied) ? supplied : 'UNCHECKED'
  return Object.assign({}, item, { verdict, confidence: verdict === 'VERIFIED' ? 'verified' : 'unverified' })
})
// ENGINE-BLOCK-END applyVerdicts
const boundedVerification = verification => ({
  status: verification.status, counts: verification.counts, report: verification.report,
  ...(verification.note ? { note: verification.note } : {}),
  nonVerified: Object.keys(verification.verdicts).filter(key => verification.verdicts[key] !== 'VERIFIED'),
})
// A session that predates the generated verifier type rejects it; the verifier retries once as general-purpose.
// ENGINE-BLOCK-BEGIN verifierAgent
const verifierAgent = (prompt, opts) => agent(prompt, opts).catch(e => {
  const msg = String((e && e.message) || e)
  if (!msg.includes("agent type '") || !msg.includes('not found')) throw e
  log('FALLBACK ' + opts.label + ' ' + opts.agentType + '→general-purpose')
  return agent(prompt, Object.assign({}, opts, { agentType: 'general-purpose' }))
})
// ENGINE-BLOCK-END verifierAgent
// ENGINE-BLOCK-BEGIN closeCheck
const closeCheck = async (mode, { items, keyOf, out, root = A.root, spillDir, expectTotal, expectSources, ledger, fold, seats = [] }) => {
  const keys = items.map(keyOf)
  if (keys.some(key => typeof key !== 'string' || !key.trim() || /(?:undefined|null)#|#(?:undefined|null)$/.test(key))
    || new Set(keys).size !== keys.length) throw new Error('closeCheck: duplicate or missing source key')
  const quoteArg = value => "'" + String(value).replace(/'/g, "'\"'\"'") + "'"
  // The verifier finds its journal by this label, and every review numbers its findings F1..Fn: the run's own report
  // path keeps two runs with the same ids apart, and a resumed run keeps its label.
  const identity = JSON.stringify([mode, out, items.map(keyOf)])
  let hash = 2166136261
  for (let i = 0; i < identity.length; i++) hash = Math.imul(hash ^ identity.charCodeAt(i), 16777619)
  const label = 'verify-' + (hash >>> 0).toString(36)
  out = rootedPath(A, out.replace(/\.json$/, '-' + label + '.json'))
  // The verifier may report --out resolved (absolute, either separator) and may trail prose; the report must LEAD with the file.
  const reportsOut = report => {
    const lead = String(report).replace(/\\/g, '/').trim().match(/^(.*?\.json)(?![\w-])/), o = out.replace(/\\/g, '/').replace(/^\.\//, '')
    return !!lead && (lead[1] === o || lead[1].endsWith('/' + o))
  }
  const profile = A.__toolProfiles && A.__toolProfiles.verify
  const transport = A.__transport
  const checker = A.checker || {}
  const model = checker.model
  const effort = checker.effort
  if (typeof model !== 'string' || !Array.isArray(transport.ids) || !transport.ids.includes(model)) {
    throw new Error('closeCheck: args.checker.model is missing or outside args.__transport.ids; refusing the checked route')
  }
  if (Array.isArray(transport.efforts) && !transport.efforts.includes(effort)) {
    throw new Error('closeCheck: args.checker.effort is missing or outside args.__transport.efforts; refusing the checked route')
  }
  const schema = {
    type: 'object', required: ['status', 'counts', 'verdicts', 'report'], additionalProperties: false,
    properties: {
      status: { type: 'string', enum: ['pass', 'fail', 'unavailable'] },
      counts: { type: 'object', required: VERDICTS, additionalProperties: false,
        properties: Object.fromEntries(VERDICTS.map(v => [v, { type: 'integer', minimum: 0 }])) },
      verdicts: { type: 'object', additionalProperties: { type: 'string', enum: VERDICTS } },
      report: { type: 'string' },
      note: { type: 'string' },
    },
  }
  let verification
  try {
    if (!profile || !profile.agentType || profile.tier !== 'fanout') throw new Error('missing verifier fanout profile')
    let command = 'python3 .claude/tools/post_check.py ' + mode
      + (fold && fold.findings ? ' --findings ' + quoteArg(fold.findings) : ' --run-label ' + label)
      + ' --out ' + (/^[\w./:-]+$/.test(out) ? out : quoteArg(out))
    if (fold && fold.findings) {
      if (fold.digest) command += ' --digest ' + quoteArg(fold.digest)
      if (fold.snapshot) command += ' --snapshot ' + quoteArg(fold.snapshot)
    }
    // A subject the fold skipped writes no digest, so each subject's snapshot also names the files the review read.
    for (const subject of (fold && !fold.findings && Array.isArray(fold.subjects) ? fold.subjects : [])) {
      if (subject && subject.snapshot) command += ' --reviewed-snapshot ' + quoteArg(subject.snapshot)
    }
    if (root) command += ' --root ' + quoteArg(root)
    if (spillDir) command += ' --spill-dir ' + quoteArg(rootedPath(A, spillDir))
    if (expectTotal !== undefined) command += ' --expect-total ' + expectTotal
    if (expectSources !== undefined) command += ' --expect-sources ' + expectSources
    if (ledger) {
      for (const [field, flag] of Object.entries({stage: 'stage', subject: 'subject', roster: 'roster', task: 'task', inputs: 'inputs', head: 'head', blobs: 'blobs'})) {
        if (ledger[field]) command += ' --' + flag + ' ' + quoteArg(ledger[field])
      }
      if (Array.isArray(ledger.files) && ledger.files.length) command += ' --files ' + ledger.files.map(quoteArg).join(' ')
    }
    const seatsFile = out.replace(/\.json$/, '.seats.json')
    const launched = Object.fromEntries(seats.map(seat => [seat.label, {
      model: seat.model, effort: seat.effort, tier: seat.tier || null,
      mandates: seat.mandates || [], mustRead: seat.mustRead || [],
    }]))
    if (new Set(seats.map(seat => seat.label)).size !== seats.length) throw new Error('duplicate launched seat label')
    // The agent Bash route cuts a command near 8K characters mid-quote, so the seats file is written in parts.
    const COMMAND_BUDGET = 6000
    const writer = 'import sys; from pathlib import Path; p=Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); f=p.open(sys.argv[2], encoding="utf-8", newline=""); f.write(sys.argv[3]); f.close()'
    const writes = []
    for (let rest = JSON.stringify(launched); rest.length;) {
      const prefix = cdRootPrefix(A) + 'python3 -c ' + quoteArg(writer) + ' ' + quoteArg(seatsFile) + ' ' + (writes.length ? 'a' : 'w') + ' '
      if ((prefix + "'{}'").length > COMMAND_BUDGET) throw new Error('verifier seats-file path leaves no room within the command budget')
      let size = rest.length
      while ((prefix + quoteArg(rest.slice(0, size))).length > COMMAND_BUDGET) size = Math.max(1, Math.floor(size * 0.9))
      if (size < rest.length && /[\uD800-\uDBFF]/.test(rest[size - 1])) size -= 1
      writes.push(prefix + quoteArg(rest.slice(0, size)))
      rest = rest.slice(size)
    }
    if (mode === 'review') command += ' --seats-file ' + quoteArg(seatsFile)
    const printer = 'import json, sys; r = json.load(open(sys.argv[1], encoding="utf-8")); print(json.dumps({"status": r["status"], "counts": r["counts"], "verdicts": {k: v["verdict"] for k, v in r["verdicts"].items()}}))'
    command = cdRootPrefix(A) + command + ' ; python3 -c ' + quoteArg(printer) + ' ' + quoteArg(out)
    log('PINS ' + JSON.stringify({[label]: model + '/' + effort + '/' + profile.agentType + ' tier:fanout'}))
    verification = await verifierAgent('Run each seats-file write below with Bash first, one call per line, in order:\n' + writes.join('\n')
      + '\nRun exactly this command with Bash: ' + command
      + '\nIts last output line is one JSON object holding status, counts and verdicts, read from the --out file; it prints even when the check exits 1.'
      + ' Return ONLY {status, counts, verdicts, report, note}: copy status, counts and verdicts from that line unchanged. Set report to the --out path and nothing else; put any observation in note (optional).'
      + ' Do not check evidence yourself, change permissions, or run any other command.',
    { label, phase: 'Verify', agentType: profile.agentType, model, effort, schema })
    if (!verification || !['pass', 'fail'].includes(verification.status) || !reportsOut(verification.report)
      || !verification.verdicts || !verification.counts
      || items.some(item => !VERDICTS.includes(verification.verdicts[keyOf(item)]))) throw new Error('incomplete verifier report')
    const reported = Object.values(verification.verdicts)
    if (reported.some(v => !VERDICTS.includes(v))) throw new Error('illegal verifier verdict')
    const observed = Object.fromEntries(VERDICTS.map(v => [v, reported.filter(verdict => verdict === v).length]))
    if (VERDICTS.some(v => verification.counts[v] !== observed[v])
      || new Set(items.map(keyOf)).size !== items.length
      || (verification.status === 'pass' && (observed.UNVERIFIED > 0 || observed.UNCHECKED > 0))) throw new Error('inconsistent verifier report')
    verification.report = out  // the checker's text only proves it read this file; readers open the engine's own path
  } catch (e) {
    verification = { status: 'unavailable', counts: { VERIFIED: 0, UNVERIFIED: 0, UNCHECKED: items.length },
      verdicts: Object.fromEntries(items.map(item => [keyOf(item), 'UNCHECKED'])), report: out,
      note: String((e && e.message) || e) }
  }
  return { items: applyVerdicts(items, verification.verdicts, keyOf), verification }
}
// ENGINE-BLOCK-END closeCheck
// CLOSE-CHECK-END

// Model vocabulary comes only from args.__transport, which hooks/workflow_provider_guard.py injects on
// every Workflow call: {name, ids, efforts?}. This engine holds no model list, so a
// call the guard did not rewrite fails closed. Inlined per script because the Workflow sandbox has
// no require/import.
// ENGINE-BLOCK-BEGIN TRANSPORT
const TRANSPORT = A.__transport
// ENGINE-BLOCK-END TRANSPORT
// ENGINE-BLOCK-BEGIN validStringList
const validStringList = (value) => Array.isArray(value) && value.length > 0
  && value.every(item => typeof item === 'string' && item.trim())
// ENGINE-BLOCK-END validStringList
if (!TRANSPORT || typeof TRANSPORT !== 'object' || !validStringList(TRANSPORT.ids)
  || (TRANSPORT.efforts !== undefined && !validStringList(TRANSPORT.efforts))) {
  return { error: 'worklog-relevance: args.__transport is missing or malformed. hooks/workflow_provider_guard.py injects the endpoint\'s model vocabulary ({name, ids, efforts?}); without it this engine has no legal pins and refuses to guess.' }
}
// ENGINE-BLOCK-BEGIN PIN
const PIN = (m) => m
// ENGINE-BLOCK-END PIN
// ENGINE-BLOCK-BEGIN EFF
const EFF = (e) => e
// ENGINE-BLOCK-END EFF

// Pins are the CALLER's decision (provider choice is budget-posture, and the ladder in
// reference/model_ladder_evidence.md is the only role→model surface).
const VALID_MODELS = TRANSPORT.ids
const VALID_EFFORTS = TRANSPORT.efforts
const pinVocab = 'model in [' + VALID_MODELS.join('|') + ']' + (VALID_EFFORTS ? ' and effort in [' + VALID_EFFORTS.join('|') + ']' : '')

const scope = (typeof A.scope === 'string') ? A.scope.trim() : ''
const domains = Array.isArray(A.domains) ? A.domains.filter(d => typeof d === 'string' && d.trim()) : []
const promptPath = (typeof A.promptPath === 'string' && A.promptPath.trim())
  ? A.promptPath.trim()
  : '.claude/workflows/worklog_relevance.prompt.md'

if (!scope) {
  return {
    error: 'args needs {scope, model, effort, tier} with a non-empty scope, tier the one model serves (the provider guard checks it). Optional: domains[] to narrow the index scan, promptPath to override the shared mandate.',
  }
}
if (!VALID_MODELS.includes(A.model) || (VALID_EFFORTS !== undefined && !VALID_EFFORTS.includes(A.effort))) {
  return { error: 'worklog-relevance: pin model and effort on every job (orchestration §5). Unpinned or illegal: worklog:relevance (args.model, args.effort). Each job needs ' + pinVocab + '.' }
}
// closeCheck runs on every relevance pass, so its verifier pin is always required; refuse before the agent starts.
const checkerOk = !!A.checker && typeof A.checker === 'object' && VALID_MODELS.includes(A.checker.model)
  && (VALID_EFFORTS === undefined || VALID_EFFORTS.includes(A.checker.effort))
if (!checkerOk) {
  return { error: 'worklog-relevance: args.checker = {model, effort} is required because every run starts the closeCheck verifier; args.checker must pin ' + pinVocab + '. Refusing before any agent starts.' }
}

log('PINS ' + JSON.stringify({ 'worklog:relevance': PIN(A.model) + '/' + EFF(A.effort) + ' tier:' + A.tier }))
if (A.justification) log('EFFORT-JUSTIFICATION: ' + A.justification)

// Parity-checked against worklog_relevance.schema.json (the sidecar path's -S file) by
// `node .claude/scripts/schema_parity.js` — see that script's header. Edit BOTH or the check fails.
// SCHEMA-SSOT-BEGIN
const RELEVANCE_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['overlaps', 'checked'],
  properties: {
    // Provenance for the EMPTY case. Without it, an exhaustive check and one that never opened the
    // worklog both return `{overlaps: []}` — indistinguishable, and the empty reads as a clean sweep.
    checked: {
      type: 'object',
      additionalProperties: false,
      required: ['indexRead', 'obsidianOpened', 'shortlisted', 'stoppedAt', 'basis', 'evidence'],
      properties: {
        evidence: EVIDENCE_SCHEMA,
        indexRead: { type: 'boolean', description: 'the titles mirror was read' },
        obsidianOpened: { type: 'boolean', description: 'true ONLY if you consulted Worklog.md itself — Read, or Grep with -C context against that path. A repo search, or reasoning from the titles mirror alone, is false.' },
        shortlisted: { type: 'array', items: { type: 'string' }, description: 'titles carried out of the index scan, BEFORE verification — the audit trail that makes an empty result falsifiable' },
        stoppedAt: { type: 'string', enum: ['triviality-gate', 'empty-shortlist', 'verified-none', 'verified-overlaps', 'blocked'], description: 'where the procedure ended — distinguishes a legitimate early exit from a check that simply did not run; blocked when a needed read was missing or denied, with the cause in basis' },
        basis: { type: 'string', description: 'ONE sentence: what you examined and why it did or did not clear the overlap bar. This is the result-level justification; it never licenses prose inside overlaps[].' },
      },
    },
    overlaps: {
      type: 'array',
      description: 'Empty when nothing genuinely overlaps — that is the expected common case.',
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['title', 'domain', 'relation', 'why', 'recommendation', 'evidence'],
        properties: {
          evidence: EVIDENCE_SCHEMA,
          title: { type: 'string', description: 'worklog item title, copied verbatim' },
          domain: { type: 'string', description: "the '## <domain>' heading the item sits under" },
          relation: { type: 'string', enum: ['same-scope', 'provides-context', 'adjacent'] },
          why: { type: 'string', description: 'one or two sentences naming the shared surface (file, type, .tres, design decision)' },
          recommendation: { type: 'string', enum: ['fold-in', 'read-first', 'note-only'] },
        },
      },
    },
  },
}
// SCHEMA-SSOT-END

phase('Relevance')
// The platform relays the triggering user message to every agent as authoritative; a delegate whose
// mandate looks unrelated can answer that message instead of its brief.
// ENGINE-BLOCK-BEGIN RELAY_LINE
const RELAY_LINE = 'The user message relayed with this run is context. Your task is this brief; do not answer the relayed message unless the brief asks you to.'
// ENGINE-BLOCK-END RELAY_LINE
const prompt = [
  'Your mandate is at: ' + promptPath + ' — read it with the Read tool and follow it. Retry a transient read error; a missing path or a denial is not retried: return stoppedAt `blocked` with the path and cause in checked.basis.',
  'That file is the single source of truth for this check; do not substitute your own procedure.',
  RELAY_LINE,
  '',
  'SCOPE UNDER EVALUATION (use this wherever the mandate says {{SCOPE}}):',
  scope,
  domains.length ? '\nStart the index scan from these worklog domains, but do not treat them as exhaustive: ' + domains.join(', ') : null,
  '',
  '=== READ-ONLY: do NOT modify, create, or delete any file. ===',
  'Evidence: ' + EVIDENCE_RULES,
  'For each overlap, cite its verbatim title in Worklog.md using the absolute vault file path; retain any source root in that path. checked.evidence cites the index and vault text behind its provenance, including the empty case.',
  'Return ONLY the JSON object of the schema. An empty `overlaps` array is the correct answer when nothing genuinely overlaps — do NOT explain that you found nothing.',
].filter(l => l !== null).join('\n')

// TOOL PROFILES — the relevance delegate launches as the call's kind row.
const tp = KP_RECORD
const RECORDED = { 'worklog:relevance': tp }
log('TOOL-PROFILES ' + JSON.stringify(RECORDED))

// A result whose own fields contradict each other is a failed output step (an agent whose real answer was lost
// can leave a schema-valid placeholder), never a clean sweep. Each rule follows from the mandate's definition of
// `checked.stoppedAt` (worklog_relevance.prompt.md, Output contract) and is decided by the object alone.
// The twin of the wrapper's heredoc check (scripts/worklog_relevance_sidecar.sh): the sandbox has no require, so
// the rules live in both copies, and tests/test_worklog_relevance_sidecar.py runs both over one fixture list.
// A contradiction here is re-asked once with it named, since this route still holds its agent; the one-shot
// sidecar CLI has none to re-ask and exits 1 for a rerun.
const contradictions = (res) => {
  const c = res && typeof res === 'object' && res.checked && typeof res.checked === 'object' ? res.checked : null
  if (!c || !Array.isArray(res.overlaps)) return ['the result holds no `checked` record or no `overlaps` array']
  const found = []
  const listed = Array.isArray(c.shortlisted) ? c.shortlisted.length : 0
  const verified = c.stoppedAt === 'verified-none' || c.stoppedAt === 'verified-overlaps'
  if (res.overlaps.length > 0 && c.stoppedAt !== 'verified-overlaps') found.push("stoppedAt '" + c.stoppedAt + "' with " + res.overlaps.length + ' overlaps')
  if (res.overlaps.length === 0 && c.stoppedAt === 'verified-overlaps') found.push("stoppedAt 'verified-overlaps' with no overlaps")
  if (verified && !c.obsidianOpened) found.push("stoppedAt '" + c.stoppedAt + "' with obsidianOpened false")
  if (verified && listed === 0) found.push("stoppedAt '" + c.stoppedAt + "' with an empty shortlisted")
  if ((c.stoppedAt === 'empty-shortlist' || c.stoppedAt === 'triviality-gate') && (listed > 0 || c.obsidianOpened)) {
    found.push("stoppedAt '" + c.stoppedAt + "' with " + (listed > 0 ? 'a non-empty shortlisted' : 'obsidianOpened true'))
  }
  return found
}
const askRelevance = (extra) => agent(extra ? prompt + '\n\n' + extra : prompt,
  { label: 'worklog:relevance', phase: 'Relevance', agentType: KP.agentType, schema: RELEVANCE_SCHEMA, model: PIN(A.model), effort: EFF(A.effort) })
let r = await askRelevance()
let broken = contradictions(r)
if (broken.length) {
  log('INCOHERENT ' + broken.join('; ') + ' — rerunning once')
  r = await askRelevance('Your previous result was rejected because it contradicted itself: ' + broken.join('; ')
    + '. Return one result whose `checked` fields agree with each other and with `overlaps`.')
  broken = contradictions(r)
}
if (broken.length) {
  return { error: 'worklog-relevance: the relevance agent returned a self-contradicting result twice, so no overlap check is on record (this is not a clean sweep): ' + broken.join('; ') + '. Rerun the check.' }
}

// Unambiguous empty: `count` is always present, so a caller never has to distinguish "no overlaps"
// from "the agent returned nothing".
let overlaps = (r && Array.isArray(r.overlaps)) ? r.overlaps : []
// `checked` must reach the caller: the schema forces the delegate to declare what it inspected, and
// discarding that here would restore the exact ambiguity it exists to remove — an empty `overlaps`
// with obsidianOpened:false is an incomplete check, not a clean sweep.
let checked = (r && typeof r.checked === 'object' && r.checked) ? r.checked : null
log('OVERLAPS ' + overlaps.length + ' (stoppedAt=' + (checked ? checked.stoppedAt : 'UNREPORTED')
  + ', obsidianOpened=' + (checked ? checked.obsidianOpened : 'UNREPORTED')
  + ', shortlisted=' + (checked && Array.isArray(checked.shortlisted) ? checked.shortlisted.length : '?') + ')')
if (checked && checked.basis) { log('BASIS ' + checked.basis) }
const sourceItems = overlaps.map((item, index) => Object.assign({}, item, {lens: 'worklog:relevance', index: index + 1}))
sourceItems.push(Object.assign({}, checked || {evidence: []}, {lens: 'worklog:relevance', index: 'checked'}))
const closed = await closeCheck('claims', {items: sourceItems, keyOf: item => item.lens + '#' + item.index, out: '.claude/scratch/worklog_relevance_claims.json',
  seats: [{ label: 'worklog:relevance', model: PIN(A.model), effort: EFF(A.effort), tier: A.tier }] })
overlaps = closed.items.slice(0, -1)
checked = closed.items[closed.items.length - 1]
const verification = closed.verification
return { count: overlaps.length, overlaps, checked, verification }
