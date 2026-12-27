// Proof for tools/semantic_search_csharp_hook.mjs: the upstream-drift and grammar-integrity gates, the
// --check probe, .searchignore scanning and C# type-chunk trimming. Runs against the installed semantic-search plugin (or SEMANTIC_SEARCH_IDLE_TEST_PLUGIN_ROOT).
//   node --test .claude/tests/test_semantic_search_csharp_hook.mjs
import { after, test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const TOOLS = path.resolve(HERE, '..', 'tools')
const HOOK = path.join(TOOLS, 'semantic_search_csharp_hook.mjs')

const REGISTRY = path.join(process.env.HARNESS_CALLER_HOME || homedir(), '.claude', 'plugins', 'installed_plugins.json')
if (!process.env.SEMANTIC_SEARCH_IDLE_TEST_PLUGIN_ROOT && !existsSync(REGISTRY)) {
	console.log('PLATFORM-SKIP-PROOF test_semantic_search_csharp_hook.mjs: no semantic-search plugin is installed on this machine')
	process.exit(0)
}

function pluginRoot() {
	if (process.env.SEMANTIC_SEARCH_IDLE_TEST_PLUGIN_ROOT) return process.env.SEMANTIC_SEARCH_IDLE_TEST_PLUGIN_ROOT
	const registry = REGISTRY
	const entries = (JSON.parse(readFileSync(registry, 'utf8')).plugins || {})['semantic-search@dreb'] || []
	const user = entries.filter((entry) => entry.scope === 'user')
	assert.equal(user.length, 1, 'expected exactly one user-scope semantic-search@dreb registration')
	return builtCopy(user[0].installPath)
}

// The registered copy when its backend is built, else the newest built version beside it: a plugin update
// leaves the registered copy unbuilt until its first launch, and the proof needs a real dist.
function builtCopy(registered) {
	const built = (root) => existsSync(path.join(root, 'dist', 'mcp-server.js'))
		&& existsSync(path.join(root, 'node_modules')) && readdirSync(path.join(root, 'node_modules')).length > 0
	const parent = path.dirname(registered)
	if (built(registered) || !existsSync(parent)) return registered
	const version = (name) => name.split('.').map((part) => (/^\d+$/.test(part) ? Number(part) : -1))
	const newer = (a, b) => { const x = version(a), y = version(b); for (let i = 0; i < Math.max(x.length, y.length); i++) { if ((x[i] ?? -1) !== (y[i] ?? -1)) return (y[i] ?? -1) - (x[i] ?? -1) } return 0 }
	const siblings = readdirSync(parent).filter((name) => built(path.join(parent, name))).sort(newer)
	if (siblings.length === 0) return registered
	console.log(`note: ${registered} is not built; the proof uses ${path.join(parent, siblings[0])}`)
	return path.join(parent, siblings[0])
}

const PLUGIN = pluginRoot()
const { buildCsharpPatch } = await import(pathToFileURL(HOOK).href)

test('H1 the reviewed upstream builds a patch that maps .cs and adds the grammar', () => {
	const { sources, revision } = buildCsharpPatch(PLUGIN)
	assert.equal(sources.size, 7)
	assert.match(revision, /^[0-9a-f]{64}$/)
	const joined = [...sources.values()].join('\n')
	assert.match(joined, /\[".cs", "csharp"\]/)
	assert.match(joined, /csharp: \[/)
})

test('H2 an upstream file with changed bytes is refused, naming the file', () => {
	const copy = mkdtempSync(path.join(tmpdir(), 'csharp-hook-'))
	try {
		cpSync(path.join(PLUGIN, 'dist'), path.join(copy, 'dist'), { recursive: true })
		// A patched file, the narrowed search's file, and one it reads without patching.
		for (const name of ['scanner.js', 'search.js', 'format.js', 'metrics/git-recency.js', 'metrics/import-graph.js']) {
			const file = path.join(copy, 'dist', name)
			const reviewed = readFileSync(file)
			writeFileSync(file, `${reviewed}\n// changed upstream\n`)
			assert.throws(() => buildCsharpPatch(copy), (error) => error.message.includes(`${name}: upstream SHA256`), name)
			writeFileSync(file, reviewed)
		}
	} finally {
		rmSync(copy, { recursive: true, force: true })
	}
})

test('H3 a grammar whose bytes changed is refused before any upstream is read', () => {
	const copy = mkdtempSync(path.join(tmpdir(), 'csharp-hook-'))
	try {
		cpSync(HOOK, path.join(copy, 'semantic_search_csharp_hook.mjs'))
		writeFileSync(path.join(copy, 'tree-sitter-c_sharp.wasm'), Buffer.from([0, 97, 115, 109]))
		const probe = spawnSync(process.execPath, ['--input-type=module', '-e',
			`import { buildCsharpPatch } from ${JSON.stringify(pathToFileURL(path.join(copy, 'semantic_search_csharp_hook.mjs')).href)}; buildCsharpPatch(${JSON.stringify(PLUGIN)})`],
		{ encoding: 'utf8' })
		assert.notEqual(probe.status, 0)
		assert.match(probe.stderr, /C# grammar checksum mismatch/)
	} finally {
		rmSync(copy, { recursive: true, force: true })
	}
})

test('H4 --check proves AST injection and fail-loud parsing on the reviewed upstream', () => {
	const out = execFileSync(process.execPath, [HOOK, '--check', PLUGIN], { encoding: 'utf8' })
	const report = JSON.parse(out)
	assert.equal(report.fileType, 'csharp')
	assert.equal(report.parseFailureRejected, true)
})

/** Run `code` in a child whose plugin modules load through the real hook; returns its JSON stdout. */
function runHooked(code) {
	const prelude = `const load = (m) => import(${JSON.stringify(pathToFileURL(path.join(PLUGIN, 'dist')).href)} + '/' + m);\n`
	const out = execFileSync(process.execPath, ['--import', pathToFileURL(HOOK).href, '--input-type=module', '-e', prelude + code], {
		encoding: 'utf8',
		env: { ...process.env, SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT: PLUGIN },
	})
	return JSON.parse(out)
}

function scanTree(searchignore) {
	const root = mkdtempSync(path.join(tmpdir(), 'csharp-hook-scan-'))
	for (const dir of ['Tests/Unit', 'Src']) mkdirSync(path.join(root, dir), { recursive: true })
	writeFileSync(path.join(root, 'Tests/Unit/ArmorTest.cs'), 'public class ArmorTest {}\n')
	writeFileSync(path.join(root, 'Src/Armor.cs'), 'public class Armor {}\n')
	writeFileSync(path.join(root, 'notes.md'), '# notes\n')
	if (searchignore !== undefined) writeFileSync(path.join(root, '.searchignore'), searchignore)
	try {
		return runHooked(`const { scanProject } = await load('scanner.js');\nconst files = await scanProject(${JSON.stringify(root)});\nprocess.stdout.write(JSON.stringify(files.map((f) => f.filePath).sort()))`)
	} finally {
		rmSync(root, { recursive: true, force: true })
	}
}

test('H5 a path listed in .searchignore is not indexed; the rest of the tree is', () => {
	assert.deepEqual(scanTree('# proofs live apart\r\nTests/\r\n'), ['Src/Armor.cs', 'notes.md'])
})

test('H6 a tree with no .searchignore scans exactly as before', () => {
	assert.deepEqual(scanTree(), ['Src/Armor.cs', 'Tests/Unit/ArmorTest.cs', 'notes.md'])
})

test('H7 a C# type chunk holds only its own lines; each member is its own chunk, indexed once', () => {
	const source = [
		'/// <summary>Armor with a café-grade finish.</summary>',
		'[GlobalClass]',
		'public partial class Armor : Resource {',
		'    [Export] public float BaseReduction = 0.25f; // café',
		'    public Armor() { ArmorCtorBodyToken(); }',
		'    public float Value { get => ArmorPropertyBodyToken; set {} }',
		'    /// <summary>Reduce damage.</summary>',
		'    public float ApplyDamageReduction(float damage) {',
		'        return damage * ArmorMethodBodyToken;',
		'    }',
		'    private sealed class Plate {',
		'        public int PlateDepth;',
		'        public void Polish() { PlateMethodBodyToken(); }',
		'    }',
		'}',
		'public struct Health { public int HealthValue { get; set; } }',
		'',
	].join('\n')
	const chunks = runHooked(`const { chunkFile } = await load('chunker.js');\nconst chunks = await chunkFile(${JSON.stringify(source)}, 'Armor.cs', 'csharp');\nprocess.stdout.write(JSON.stringify(chunks.map(({ name, kind, content }) => ({ name, kind, content }))))`)
	const one = (name, kind) => {
		const found = chunks.filter((c) => c.name === name && c.kind === kind)
		assert.equal(found.length, 1, `expected one ${kind} ${name}: ${JSON.stringify(chunks)}`)
		return found[0].content
	}
	assert.equal(one('Armor', 'class'), [
		'[GlobalClass]',
		'public partial class Armor : Resource {',
		'    [Export] public float BaseReduction = 0.25f; // café',
		'    /// <summary>Reduce damage.</summary>',
		'}',
	].join('\n'), 'the type keeps its attributes, declaration, fields and comments; non-ASCII text does not shift the cut')
	assert.match(one('ApplyDamageReduction', 'method'), /ArmorMethodBodyToken/)
	assert.match(one('Armor', 'constructor'), /ArmorCtorBodyToken/)
	assert.match(one('Value', 'property'), /ArmorPropertyBodyToken/)
	const plate = one('Plate', 'class')
	assert.match(plate, /PlateDepth/)
	assert.ok(!plate.includes('PlateMethodBodyToken'), 'nested class Plate still carries its method body')
	assert.match(one('Polish', 'method'), /PlateMethodBodyToken/)
	const health = one('Health', 'struct')
	assert.match(health, /public struct Health \{/)
	assert.ok(!health.includes('get; set;'), 'a one-line struct still carries its property')
	for (const token of ['BaseReduction', 'ArmorCtorBodyToken', 'ArmorPropertyBodyToken', 'ArmorMethodBodyToken', 'PlateDepth', 'PlateMethodBodyToken', 'get; set;']) {
		assert.equal(chunks.filter((c) => c.content.includes(token)).length, 1, `${token} is not indexed exactly once`)
	}
})

const chunkCsharp = (source) => runHooked(`const { chunkFile } = await load('chunker.js');\nconst chunks = await chunkFile(${JSON.stringify(source)}, 'Probe.cs', 'csharp');\nprocess.stdout.write(JSON.stringify(chunks.map(({ name, kind, content }) => ({ name, kind, content }))))`)

test('H8 a C# gap of only namespace, using and directive lines is not a chunk; a gap with code is', () => {
	const preamble = chunkCsharp([
		'#nullable enable',
		'namespace Acme.Storage;',
		'',
		'using System;',
		'using global::Godot;',
		'using GCol = Godot.Collections;',
		'// shared aliases',
		'',
		'public class Inventory { }',
		'',
	].join('\n'))
	assert.deepEqual(preamble.map((c) => c.kind), ['class'], JSON.stringify(preamble))
	const withCode = chunkCsharp([
		'namespace Acme.Storage;',
		'using System;',
		'public delegate void InventoryChanged(int slot);',
		'[assembly: InternalsVisibleTo("Tests")]',
		'using Godot;',
		'public class Inventory { }',
		'',
	].join('\n'))
	assert.ok(withCode.some((c) => c.kind === 'file' && c.content.includes('delegate void InventoryChanged')), JSON.stringify(withCode))
	const documented = chunkCsharp('using System;\nusing Godot;\nnamespace Foo;\n/// <summary>Inventory tracks every stored item.</summary>\npublic class Inventory { }\n')
	assert.ok(documented.some((c) => c.content.includes('Inventory tracks every stored item')), `a type's /// summary stays indexed: ${JSON.stringify(documented)}`)
	const typeless = chunkCsharp('namespace Foo;\nusing System;\nusing Godot;\nusing GCol = Godot.Collections;\nusing Sys = System.IO;\n')
	assert.equal(typeless.length, 1, 'a file with no declarations stays one whole-file chunk')
})

test('H9 documents embed in length order, so a batch pads to similar lengths; vectors return in input order', () => {
	const texts = ['ccc', 'a', 'eeeee', 'bb', 'dddd', 'a', 'ffffff']
	const run = runHooked(`const { Embedder } = await load('embedder.js');
const e = new Embedder({ batchSize: 2 });
const batches = [];
const progress = [];
e.extractor = async (batch) => { batches.push(batch); return { data: Float32Array.from(batch.map((t) => t.length)) } };
const vectors = await e.embedDocuments(${JSON.stringify(texts)}, (phase, done, total) => progress.push([phase, done, total]));
process.stdout.write(JSON.stringify({ batches, progress, vectors: vectors.map((v) => Array.from(v)) }))`)
	const lengths = run.batches.flat().map((t) => t.length)
	assert.deepEqual(lengths, [...lengths].sort((a, b) => a - b), `embedded out of length order: ${JSON.stringify(run.batches)}`)
	assert.deepEqual(run.vectors, texts.map((t) => [t.length]), 'each vector belongs to its own input text')
	assert.deepEqual(run.progress.at(-1), ['embedding', texts.length, texts.length], 'progress still counts every document')
})

// Folder narrowing (restrictToDir), through the real SearchEngine over a real index. The embedder is a
// stand-in (word-hash vectors), so these cases say nothing about the real model.
const SEARCH_PRELUDE = `
const { SearchEngine } = await load('search.js');
const vector = (text) => {
	const v = new Float32Array(32);
	for (const word of text.toLowerCase().match(/[a-z]+/g) ?? []) v[[...word].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 32, 0)] += 1;
	const length = Math.hypot(...v) || 1;
	return v.map((x) => x / length);
};
const embedder = { embedQuery: async (t) => vector(t), embedDocuments: async (ts) => ts.map(vector), dispose() {} };
const results = [];
for (const [root, calls] of runs) {
	const engine = new SearchEngine(root);
	engine.getOrCreateEmbedder = async () => embedder;
	for (const [query, options] of calls) {
		results.push((await engine.search(query, options)).map(({ chunk, scores, rank }) => ({ file: chunk.filePath, at: chunk.filePath + ':' + chunk.startLine, rank, scores })));
	}
	await engine.close();
}
process.stdout.write(JSON.stringify(results));
`

function search(runs, { hooked = true } = {}) {
	const load = `const load = (m) => import(${JSON.stringify(pathToFileURL(path.join(PLUGIN, 'dist')).href)} + '/' + m);\n`
	const args = hooked ? ['--import', pathToFileURL(HOOK).href] : []
	const env = { ...process.env }
	if (hooked) env.SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT = PLUGIN
	else delete env.SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT
	const code = `${load}const runs = ${JSON.stringify(runs)};\n${SEARCH_PRELUDE}`
	return JSON.parse(execFileSync(process.execPath, [...args, '--input-type=module', '-e', code], { encoding: 'utf8', env, maxBuffer: 1 << 27 }))
}

function plant(root, files) {
	for (const [name, body] of Object.entries(files)) {
		mkdirSync(path.dirname(path.join(root, name)), { recursive: true })
		writeFileSync(path.join(root, name), body)
	}
}

// `notes/` holds weak matches. More than the plugin's 1000-candidate cut of stronger ones lie outside it.
const NOTES = {
	'notes/ledger.md': '# Ledger\nthe ledger records one loot entry among quiet words about weather harbors and lanterns\n',
	'notes/walk.md': '# Walk\na long walk by the river where someone mentioned scatter once between birds and reeds\n',
	'notes/deep/garden.md': '# Garden\nthe gardener saved a seed packet beside clay pots twine gloves and a watering can\n',
	'notes/tea.md': '# Tea\nkettle steam porcelain\n',
	'notes/hub1.js': "import shared from '../shared/common.js'\nimport leaf from './leaf.js'\nexport function lootHubOne() { return 'loot scatter seed' }\n",
	'notes/hub2.js': "import shared from '../shared/common.js'\nexport function lootHubTwo() { return 'loot scatter seed' }\n",
	'notes/hub3.js': "import shared from '../shared/common.js'\nexport function lootHubThree() { return 'loot scatter seed' }\n",
	'notes/leaf.js': "export function leaf() { return 'loot' }\n",
}
const OUTSIDE = {
	'crowd/loot.md': Array.from({ length: 1100 }, (_, i) => `## loot scatter seed ${i}\nloot scatter seed loot scatter seed\n`).join(''),
	'notes-old/loot.md': '# loot scatter seed\nloot scatter seed loot scatter seed\n',
	'shared/common.js': 'export const common = 1\n',
	// An outside file that imports many of the folder's, so it would collect the largest import score.
	'shared/all.js': [1, 2, 3].map((n) => `import h${n} from '../notes/hub${n}.js'\n`).join(''),
}
const QUERY = 'loot scatter seed'
const narrowed = (restrict, limit = 100) => [QUERY, { pathFilter: restrict, limit }]

let trees
function fixture() {
	if (trees) return trees
	const base = mkdtempSync(path.join(tmpdir(), 'csharp-hook-folder-'))
	const whole = path.join(base, 'whole')
	const solo = path.join(base, 'solo')
	plant(whole, { ...NOTES, ...OUTSIDE })
	plant(solo, NOTES)
	trees = { base, whole, solo }
	return trees
}
after(() => trees && rmSync(trees.base, { recursive: true, force: true }))

test('H10 a narrowed search returns the folder matches up to limit, however many stronger ones lie outside it', () => {
	const { whole } = fixture()
	const [three, all] = search([[whole, [narrowed('notes', 3), narrowed('notes')]]])
	assert.equal(three.length, 3, JSON.stringify(three))
	assert.ok(three.every((r) => r.file.startsWith('notes/')), JSON.stringify(three))
	assert.deepEqual([...new Set(all.map((r) => r.file))].sort(), Object.keys(NOTES).sort())
})

test('H11 every score of a narrowed search is counted within the folder, as if the index held only it', () => {
	const { whole, solo } = fixture()
	const [inWhole, alone] = search([[whole, [narrowed('notes')]], [solo, [[QUERY, { limit: 100 }]]]])
	const byAt = (results) => new Map(results.map((r) => [r.at, r.scores]))
	const got = byAt(inWhole)
	const want = byAt(alone)
	assert.deepEqual([...got.keys()].sort(), [...want.keys()].sort())
	for (const [at, scores] of want) {
		for (const metric of ['cosine', 'pathMatch', 'symbolMatch', 'importGraph', 'gitRecency']) {
			assert.ok(Math.abs(got.get(at)[metric] - scores[metric]) < 1e-9, `${at} ${metric}: ${got.get(at)[metric]} narrowed, ${scores[metric]} alone`)
		}
		// BM25 term rarity is counted over the whole index; which chunks match, and the folder's best being 1, are not.
		assert.equal(got.get(at).bm25 > 0, scores.bm25 > 0, `${at} bm25 ${got.get(at).bm25} narrowed, ${scores.bm25} alone`)
	}
	assert.equal(Math.max(...inWhole.map((r) => r.scores.bm25)), 1)
	assert.ok(alone.some((r) => r.scores.importGraph > 0), 'the fixture reaches no import score')
})

test('H12 a search with no restrictToDir returns exactly what the unpatched plugin returns', () => {
	const { whole } = fixture()
	const runs = [[whole, [[QUERY, {}], ['lootHubOne', {}], ['notes/leaf.js', { limit: 7 }]]]]
	const stock = search(runs, { hooked: false })
	assert.ok(stock.every((results) => results.length > 0))
	assert.deepEqual(search(runs), stock)
})

test('H13 restrictToDir names a folder or a file, not a string prefix', () => {
	const { whole } = fixture()
	const [plain, slashed, file, nowhere, cased] = search([[whole, [narrowed('notes'), narrowed('notes/'), narrowed('notes/tea.md'), narrowed('nowhere'), narrowed('NOTES')]]])
	assert.ok(plain.length > 0 && plain.every((r) => r.file.startsWith('notes/')), JSON.stringify(plain.map((r) => r.file)))
	assert.deepEqual(slashed, plain)
	assert.deepEqual([...new Set(file.map((r) => r.file))], ['notes/tea.md'])
	assert.deepEqual(nowhere, [])
	// Windows names one folder in any case; elsewhere NOTES is another folder.
	assert.deepEqual(cased, process.platform === 'win32' ? plain : [])
})

// Git recency, over real repositories. GIT_TRACE records every git the child runs, so a case counts history reads.
const gitIn = (root, args, when) => execFileSync('git', ['-C', root, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false', '-c', 'core.autocrlf=false', ...args], {
	encoding: 'utf8',
	env: when ? { ...process.env, GIT_AUTHOR_DATE: when, GIT_COMMITTER_DATE: when } : process.env,
}).trim()

function commit(root, files, day) {
	plant(root, files)
	gitIn(root, ['add', '-A'])
	gitIn(root, ['commit', '-q', '-m', 'step'], `2020-01-${String(day).padStart(2, '0')}T00:00:00Z`)
}

/** Three dated commits, the middle one renaming a file, and one file git does not track. */
function history(t) {
	const base = mkdtempSync(path.join(tmpdir(), 'csharp-hook-git-'))
	t.after(() => rmSync(base, { recursive: true, force: true }))
	const root = path.join(base, 'repo')
	mkdirSync(root)
	gitIn(root, ['init', '-q'])
	const note = (word) => `# ${word}\nloot scatter seed ${word}\n`
	commit(root, { 'a.md': note('amber'), 'b.md': note('birch'), 'sub/c.md': note('cedar'), '.gitignore': '.search-index/\n' }, 1)
	gitIn(root, ['mv', 'b.md', 'moved.md'])
	commit(root, {}, 5)
	commit(root, { 'sub/c.md': note('cedar again') }, 9)
	plant(root, { 'loose.md': note('loose') })
	return { base, root, note }
}

/** Run `body` in one hooked child with `search(root)`, `text(root)`, `reads()` and `recency` in scope. */
function recencyRun(base, body) {
	const trace = path.join(mkdtempSync(path.join(base, 'trace-')), 'git.log')
	const dist = JSON.stringify(pathToFileURL(path.join(PLUGIN, 'dist')).href)
	const code = `
import { existsSync, readFileSync, renameSync, chmodSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
const load = (m) => import(${dist} + '/' + m);
const { SearchEngine } = await load('search.js');
const { formatResults } = await load('format.js');
const recency = await load('metrics/git-recency.js');
const vector = () => new Float32Array([1, 0]);
const embedder = { embedQuery: async () => vector(), embedDocuments: async (ts) => ts.map(vector), dispose() {} };
const engines = new Map();
const raw = async (root) => {
	if (!engines.has(root)) { const e = new SearchEngine(root); e.getOrCreateEmbedder = async () => embedder; engines.set(root, e); }
	return engines.get(root).search('loot scatter seed', {});
};
const search = async (root) => (await raw(root)).map(({ chunk, scores, rank }) => ({ file: chunk.filePath, rank, scores }));
const text = async (root) => formatResults(await raw(root));
const reads = () => (existsSync(${JSON.stringify(trace)}) ? readFileSync(${JSON.stringify(trace)}, 'utf8').split('\\n').filter((l) => /built-in: git log /.test(l)).length : 0);
const out = await (async () => { ${body} })();
for (const e of engines.values()) await e.close();
process.stdout.write(JSON.stringify(out));
`
	const out = execFileSync(process.execPath, ['--import', pathToFileURL(HOOK).href, '--input-type=module', '-e', code], {
		encoding: 'utf8', env: { ...process.env, SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT: PLUGIN, GIT_TRACE: trace }, maxBuffer: 1 << 27,
	})
	return JSON.parse(out)
}

const byFile = (results) => Object.fromEntries(results.map((r) => [r.file, r.scores.gitRecency ?? 0]))

test('H14 with a history that reads, ranks and every score are exactly the unpatched plugin\'s, renames included', (t) => {
	const { root } = history(t)
	const runs = [[root, [['loot scatter seed', {}], ['moved.md', { limit: 3 }], ['cedar', { pathFilter: '' }]]]]
	const stock = search(runs, { hooked: false })
	assert.equal(byFile(stock[0])['moved.md'], 0.5, `the renamed file carries its rename date: ${JSON.stringify(byFile(stock[0]))}`)
	assert.deepEqual(search(runs), stock)
})

test('H15 one project at one HEAD reads its history once; a commit, a checkout or another project reads afresh', (t) => {
	const { base, root, note } = history(t)
	const other = path.join(base, 'other')
	mkdirSync(other)
	gitIn(other, ['init', '-q'])
	commit(other, { 'z.md': note('zinc') }, 2)
	const before = gitIn(root, ['rev-parse', 'HEAD'])
	commit(root, { 'a.md': note('amber later') }, 13)
	const after = gitIn(root, ['rev-parse', 'HEAD'])
	gitIn(root, ['checkout', '-q', before])
	const at = JSON.stringify(root)
	const got = recencyRun(base, `
		const checkout = (ref) => execFileSync('git', ['-C', ${at}, 'checkout', '-q', ref]);
		const steps = [];
		const step = async (r) => { const results = await search(r); steps.push({ reads: reads(), results }); };
		await step(${at});
		await step(${at});
		checkout(${JSON.stringify(after)});
		await step(${at});
		checkout(${JSON.stringify(before)});
		await step(${at});
		await step(${JSON.stringify(other)});
		await step(${at});
		return steps;`)
	assert.deepEqual(got.map((s) => s.reads), [1, 1, 2, 3, 4, 4])
	assert.deepEqual(got[1].results, got[0].results)
	assert.equal(byFile(got[2].results)['a.md'], 1, 'the new commit is counted')
	assert.ok(byFile(got[3].results)['a.md'] < 1, 'the checkout is counted')
})

test('H16 two searches at the same moment share one history read', (t) => {
	const { base, root } = history(t)
	const got = recencyRun(base, `
		const chunks = [{ id: 1, filePath: 'a.md' }, { id: 2, filePath: 'sub/c.md' }];
		const both = await Promise.all([1, 2].map(() => recency.computeGitRecencyScores(${JSON.stringify(root)}, chunks)));
		return { reads: reads(), both: both.map((m) => [...m]) };`)
	assert.equal(got.reads, 1)
	assert.deepEqual(got.both, [[[1, 0], [2, 1]], [[1, 0], [2, 1]]])
})

test('H17 a history read that fails is said in the result and never kept; the next search reads again', (t) => {
	const { base, root } = history(t)
	const parent = gitIn(root, ['rev-parse', 'HEAD~1'])
	const object = path.join(root, '.git', 'objects', parent.slice(0, 2), parent.slice(2))
	const got = recencyRun(base, `
		const object = ${JSON.stringify(object)};
		chmodSync(object, 0o666);
		renameSync(object, object + '.gone');
		const failed = await text(${JSON.stringify(root)});
		const again = await text(${JSON.stringify(root)});
		const failedReads = reads();
		renameSync(object + '.gone', object);
		const healed = await text(${JSON.stringify(root)});
		return { failed, again, failedReads, healed, reads: reads() };`)
	assert.match(got.failed, /Git recency was not counted \(/)
	assert.match(got.again, /Git recency was not counted \(/)
	assert.equal(got.failedReads, 2, 'a failed read was kept')
	assert.doesNotMatch(got.healed, /Git recency was not counted/)
	assert.match(got.healed, /gitRecency=1\.00/)
	assert.equal(got.reads, 3)
})

test('H18 a history read that runs past its limit is a failed read, named as such', async (t) => {
	const { base, root } = history(t)
	const [, source] = [...buildCsharpPatch(PLUGIN).sources].find(([url]) => url.endsWith('/git-recency.js')) ?? ['', '']
	const cut = source.replace(/const GIT_TIMEOUT_MS = \d+;/, 'const GIT_TIMEOUT_MS = 1;')
	assert.notEqual(cut, source, 'the hook patches git-recency.js')
	const hurried = path.join(base, 'hurried.mjs')
	writeFileSync(hurried, cut)
	const { computeGitRecencyScores } = await import(pathToFileURL(hurried).href)
	const scores = await computeGitRecencyScores(root, [{ id: 1, filePath: 'a.md' }])
	assert.match(scores.unread ?? '', /ran past/)
	assert.deepEqual([...scores], [[1, 0.5]])
})

test('H19 a folder with no history to read is not reported as a failed read', (t) => {
	const { base, note } = history(t)
	const plain = path.join(base, 'plain')
	const unborn = path.join(base, 'unborn')
	for (const root of [plain, unborn]) plant(root, { 'a.md': note('amber') })
	gitIn(unborn, ['init', '-q'])
	const got = recencyRun(base, `return [await text(${JSON.stringify(plain)}), await text(${JSON.stringify(unborn)})];`)
	for (const text of got) {
		assert.match(text, /a\.md/)
		assert.doesNotMatch(text, /Git recency was not counted/)
	}
})
