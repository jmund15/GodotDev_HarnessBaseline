import { createHash } from 'node:crypto'
import { readFileSync, realpathSync } from 'node:fs'
import { registerHooks } from 'node:module'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

// Source patches to the stock backend, made at load: C# AST indexing, .searchignore, length-ordered embedding,
// folder-narrowed (restrictToDir) ranking and one git history read per HEAD. Unreviewed bytes in a pinned file
// turn all off; search still runs.
const GRAMMAR = fileURLToPath(new URL('./tree-sitter-c_sharp.wasm', import.meta.url))
const GRAMMAR_SHA256 = '6f69e1cae44e1c32c1eccc170dc5a9778fb94ff716f71113fe1f8c4299aa2f40'
// Reviewed DreB 2.71.0 bytes. Even unchanged anchors cannot prove changed callers safe.
const UPSTREAM = {
	'scanner.js': 'f55c8eb49b1fe0d6f6c6408fbd28203cce3acd39785405403a6c2ac69a10e5d3',
	'chunker.js': '21405cfbb9ba90c6c79035662275fb8e6a3e4efa131614eb74692653e6fd9efa',
	'tree-sitter-chunker.js': '23fc510669da81397d139e6baefad7e3a9ac7b9182ada542a9f6b3c763cd4a7f',
	'embedder.js': 'bb498ec67885351f85a30c3204890b18cc8f9dd7d993f1dbeb5bd16445f3e021',
	'search.js': '82c7cab53142f83ba9a3036d4eb0d0838ada26b5f099d685e24a99214e3528cf',
	'format.js': '03e3f8771e24baafe010894f2338c23e02de0d7bdc404c59068afa7356ee80a6',
	'metrics/git-recency.js': '90848985692793eca04fca99f171f5a5f75ec7cba948e47d0968c97f00468c07',
	// Not patched: folderView stands in for the database these read, so their changes need the same review.
	'db.js': 'da12d3cf5f410efd0cb942941c67f3ec55c786a03d46aea63b464ae801cc674c',
	'metrics/bm25.js': 'd5ccc1bb47e02c5fbf31c3a1f3cdd3478536b233bd0cb0576466de55c4ec1676',
	'metrics/import-graph.js': 'be7fb09f787019e11c9d1ad27f95d752b078b5a1d09df906506dd25c1aab6717',
}
const CSHARP_EXTRACTORS = [
	['class_declaration', 'class'], ['struct_declaration', 'struct'],
	['interface_declaration', 'interface'], ['enum_declaration', 'enum'],
	['record_declaration', 'record'], ['method_declaration', 'method'],
	['constructor_declaration', 'constructor'], ['property_declaration', 'property'],
]
const hash = (bytes) => createHash('sha256').update(bytes).digest('hex')

// Injected into tree-sitter-chunker.js as source; each may reference only its argument.
function isCsharpPreamble(content) {
	const preambleLine = /^\s*(?:(?:global\s+)?using\s+[^;(]*;|namespace\s+[\w.]+\s*[;{]?|[{}]|#.*|\/\/(?!\/).*)?\s*$/
	return content.split('\n').every((line) => preambleLine.test(line))
}

function trimCsharpTypes(regions) {
	const typeKinds = new Set(['class', 'struct', 'interface', 'enum', 'record'])
	return regions.map((region) => {
		if (!typeKinds.has(region.kind)) return region
		const members = regions
			.filter((r) => r !== region && r.startIndex >= region.startIndex && r.endIndex <= region.endIndex)
			.sort((a, b) => a.startIndex - b.startIndex || b.endIndex - a.endIndex)
		let content = ''
		let cursor = region.startIndex
		for (const member of members) {
			if (member.startIndex < cursor) continue
			content += region.content.slice(cursor - region.startIndex, member.startIndex - region.startIndex)
			cursor = member.endIndex
		}
		content += region.content.slice(cursor - region.startIndex)
		return { ...region, content: content.split('\n').filter((line) => line.trim()).join('\n') }
	})
}

// Injected into search.js as source. The stock engine scores, cuts and ranks over the whole index and
// drops outside chunks last, so a narrowed search reads the index through this view of the folder alone.
// BM25 term rarity stays index-wide: FTS5 computes it.
function folderView(db, chunks) {
	const ids = new Set(chunks.map((c) => c.id))
	const fileIds = new Set(chunks.map((c) => c.fileId))
	const own = (byChunk) => new Map([...byChunk].filter(([id]) => ids.has(id)))
	return {
		ftsSearch: (query, limit) => db.ftsSearch(query, -1).filter((r) => ids.has(r.chunkId)).slice(0, limit),
		getAllEmbeddings: (model) => own(db.getAllEmbeddings(model)),
		getAllSymbols: () => own(db.getAllSymbols()),
		getAllFiles: () => db.getAllFiles().filter((f) => fileIds.has(f.id)),
		getImportsFrom: (fileId) => db.getImportsFrom(fileId),
		getImportersOf: (target) => db.getImportersOf(target).filter((id) => fileIds.has(id)),
	}
}

// The folder itself or anything below it: `src` is not `src-old`. Windows names one folder in any case.
function inFolder(filePath, folder) {
	const fold = (s) => (process.platform === 'win32' ? s.toLowerCase() : s)
	const base = fold(folder.replace(/\/+$/, ''))
	const file = fold(filePath)
	return file === base || file.startsWith(`${base}/`)
}

// Injected into git-recency.js as source. Searches at one HEAD share one history read, one in flight included;
// a read that fails is dropped, so the next search reads again.
async function headTimestamps(projectRoot) {
	let head
	try {
		head = (await execFile('git', ['rev-parse', '--verify', '--quiet', 'HEAD'], { cwd: projectRoot, timeout: GIT_TIMEOUT_MS, encoding: 'utf-8' })).stdout.trim()
	} catch (error) {
		// No commit or no repository: there is no history to count, the same on every run.
		if (!error.killed && (error.code === 1 || /not a git repository/i.test(error.stderr ?? ''))) return new Map()
		throw error
	}
	let read = historyReads.get(projectRoot)
	if (read?.head !== head) {
		read = { head, timestamps: getFileTimestamps(projectRoot, { has: () => true }, head) }
		historyReads.set(projectRoot, read)
		read.timestamps.catch(() => { if (historyReads.get(projectRoot) === read) historyReads.delete(projectRoot) })
	}
	return read.timestamps
}

function unreadReason(error) {
	// A timeout kills git and leaves no exit code; an overflowing buffer carries a string code.
	if (error.killed && !error.code) return `git ran past ${GIT_TIMEOUT_MS / 1000} s`
	return (error.stderr?.trim() || error.message).split('\n')[0]
}

function replaceOnce(source, anchor, replacement, name) {
	if (source.split(anchor).length !== 2) throw new Error(`C# hook drift: ${name}: anchor ${JSON.stringify(anchor)} is not unique`)
	return source.replace(anchor, replacement)
}

export function buildCsharpPatch(pluginRoot) {
	const grammar = readFileSync(GRAMMAR)
	if (hash(grammar) !== GRAMMAR_SHA256) throw new Error('C# grammar checksum mismatch')
	const sources = new Map()
	for (const [name, expected] of Object.entries(UPSTREAM)) {
		const filename = realpathSync(path.join(pluginRoot, 'dist', name))
		const bytes = readFileSync(filename)
		if (hash(bytes) !== expected) throw new Error(`C# hook drift: ${name}: upstream SHA256 ${hash(bytes)} is not reviewed; repin and rerun proofs before installing`)
		let source = bytes.toString('utf8')
		const replace = (anchor, replacement) => { source = replaceOnce(source, anchor, replacement, name) }
		if (name === 'scanner.js') {
			replace('const EXTENSION_MAP = new Map([', 'const EXTENSION_MAP = new Map([\n    [".cs", "csharp"],')
			// .searchignore drops tracked paths from the index without hiding them from git.
			replace('        loadGitignore(ig, projectRoot, projectRoot);\n', '        loadGitignore(ig, projectRoot, projectRoot);\n        const searchignorePath = join(projectRoot, ".searchignore");\n        if (existsSync(searchignorePath)) ig.add(readFileSync(searchignorePath, "utf-8"));\n')
		} else if (name === 'embedder.js') {
			// A batch pads every text to its longest member, so index-order batches spent ~2.8x the real tokens
			// on padding. Embedding in length order keeps each text's vector and returns them in input order.
			replace('            const batch = texts.slice(i, i + this.batchSize);', '            const batch = sorted.slice(i, i + this.batchSize);')
			replace('        for (let i = 0; i < total; i += this.batchSize) {', '        const order = texts.map((_, k) => k).sort((a, b) => texts[a].length - texts[b].length);\n        const sorted = order.map((k) => texts[k]);\n        for (let i = 0; i < total; i += this.batchSize) {')
			replace('                results.push(data.slice(start, start + dim));', '                results[order[i + j]] = data.slice(start, start + dim);')
		} else if (name === 'chunker.js') {
			replace('const TREE_SITTER_LANGUAGES = new Set([', 'const TREE_SITTER_LANGUAGES = new Set([\n    "csharp",')
			replace('        catch {', '        catch (error) {\n            if (fileType === "csharp") throw error;')
		} else if (name === 'search.js') {
			replace('const db = indexManager.getDb();', 'let db = indexManager.getDb();')
			replace('allChunks = allChunks.filter((c) => c.filePath.startsWith(filter));', 'allChunks = allChunks.filter((c) => inFolder(c.filePath, filter));\n                db = folderView(db, allChunks);')
			replace('function collectCandidateIds(', `${folderView.toString()}\n${inFolder.toString()}\nfunction collectCandidateIds(`)
			replace('            return results;\n', '            results.recencyUnread = recencyScores.unread;\n            return results;\n')
		} else if (name === 'format.js') {
			replace('    return lines.join("\\n");', '    if (results.recencyUnread) lines.push("", `Git recency was not counted (${results.recencyUnread}): every file scored neutral, so ranks can differ from a search that counted it. The next search reads the history again.`);\n    return lines.join("\\n");')
		} else if (name === 'metrics/git-recency.js') {
			// Stock reads the history on every search and drops a failed read, so the same query ranks by machine load.
			// The limit is paid once per HEAD here. Loaded-machine reads of 15,714 commits: 15-45 s with rename
			// detection, 9-11 s with --no-renames, which lists the same files.
			replace('const GIT_TIMEOUT_MS = 15000;', 'const GIT_TIMEOUT_MS = 60000;')
			replace('export async function computeGitRecencyScores(', `const historyReads = new Map();\n${headTimestamps.toString()}\n${unreadReason.toString()}\nexport async function computeGitRecencyScores(`)
			replace('        const fileTimestamps = await getFileTimestamps(projectRoot, uniquePaths);\n', '        const history = await headTimestamps(projectRoot);\n        const fileTimestamps = new Map([...uniquePaths].filter((p) => history.has(p)).map((p) => [p, history.get(p)]));\n')
			replace('    catch {\n        // Git unavailable entirely', '    catch (error) {\n        scores.unread = unreadReason(error);\n        // Git unavailable entirely')
			replace('async function getFileTimestamps(projectRoot, targetPaths) {', 'async function getFileTimestamps(projectRoot, targetPaths, head) {')
			replace('["log", "--max-count=10000",', '["log", head, "--no-renames", "--max-count=10000",')
			replace('    catch {\n        // Git unavailable or failed — return empty map\n    }', '    catch (error) {\n        throw error;\n    }')
		} else if (name === 'tree-sitter-chunker.js') {
			replace('const GRAMMAR_PATHS = {', `const GRAMMAR_PATHS = {\n    csharp: ${JSON.stringify(GRAMMAR)},`)
			const extractors = CSHARP_EXTRACTORS.map(([type, kind]) => `        { type: "${type}", kind: "${kind}", getName: nameField },`).join('\n')
			replace('const LANGUAGE_EXTRACTORS = {', `const LANGUAGE_EXTRACTORS = {\n    csharp: [\n${extractors}\n    ],`)
			// Stock outermost-only extraction drops every member of a named type. C# keeps members as
			// their own chunks and cuts their text out of each enclosing type, so every line is indexed once.
			replace('            content: node.text,\n        });', '            content: node.text,\n            startIndex: node.startIndex,\n            endIndex: node.endIndex,\n        });')
			replace('function extractRegions(', `${trimCsharpTypes.toString()}\n${isCsharpPreamble.toString()}\nfunction extractRegions(`)
			// A gap of only namespace, using and directive lines matches every query on its imports and says nothing.
			replace('        const gaps = collectGaps(regions, sourceLines, filePath, language);', '        const gaps = collectGaps(regions, sourceLines, filePath, language).filter((gap) => language !== "csharp" || !isCsharpPreamble(gap.content));')
			replace('    // Remove nested regions — keep only outermost', '    if (extractors === LANGUAGE_EXTRACTORS.csharp) return trimCsharpTypes(raw);\n    // Remove nested regions — keep only outermost')
			// Gap coverage uses the union of enclosing types, not overlapping members.
			replace('        cursor = region.endLine + 1;', '        cursor = Math.max(cursor, region.endLine + 1);')
			replace('        const lines = content.split("\\n");', '        if (language === "csharp") throw new Error("C# AST parse failed");\n        const lines = content.split("\\n");')
		} else continue
		sources.set(pathToFileURL(filename).href, source)
	}
	return { sources, revision: hash(Buffer.concat([readFileSync(fileURLToPath(import.meta.url)), grammar])) }
}

async function activate(pluginRoot) {
	const { sources } = buildCsharpPatch(pluginRoot)
	registerHooks({
		load(url, context, nextLoad) {
			const result = nextLoad(url, context)
			const source = sources.get(url)
			return source === undefined ? result : { ...result, source }
		},
	})
	const scanner = await import(pathToFileURL(realpathSync(path.join(pluginRoot, 'dist/scanner.js'))).href)
	const { chunkFile } = await import(pathToFileURL(realpathSync(path.join(pluginRoot, 'dist/chunker.js'))).href)
	const sample = `public class Armor {
    public Armor() {}
    public float Value { get; set; }
    public float ApplyDamageReduction(float damage) => damage * Value;
}
public struct Health { public int Value { get; set; } }
public interface IArmor { float Value { get; } }
public enum Element { Fire, Earth }
public record Hit(float Damage);
public record struct Packet(float Damage);
`
	const chunks = await chunkFile(sample, 'probe.cs', 'csharp')
	const expected = ['Armor', 'Health', 'IArmor', 'Element', 'Hit', 'Packet', 'ApplyDamageReduction', 'Value']
	for (const name of expected) {
		if (!chunks.some((c) => c.name === name && c.fileType === 'csharp')) throw new Error(`C# AST smoke failed: missing ${name}`)
	}
	for (const [, kind] of CSHARP_EXTRACTORS) {
		if (!chunks.some((c) => c.kind === kind)) throw new Error(`C# AST smoke failed: missing ${kind}`)
	}
	if (scanner.detectFileType('probe.cs') !== 'csharp') throw new Error('C# scanner injection failed')
	return { fileType: scanner.detectFileType('probe.cs'), nonCsharpType: scanner.detectFileType('probe.py'), chunks: chunks.map(({ name, kind }) => ({ name, kind })) }
}

async function probeParseFailure(pluginRoot) {
	const { chunkFile } = await import(pathToFileURL(realpathSync(path.join(pluginRoot, 'dist/chunker.js'))).href)
	try { await chunkFile(null, 'invalid.cs', 'csharp') } catch { return true }
	throw new Error('C# AST errors silently fall back to plaintext')
}

// Two entry points: `--check <pluginRoot>` (CLI probe) and `--import` activation via SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT.

if (process.argv[2] === '--check' && process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	try {
		const pluginRoot = path.resolve(process.argv[3])
		const result = await activate(pluginRoot)
		result.parseFailureRejected = await probeParseFailure(pluginRoot)
		process.stdout.write(JSON.stringify(result) + '\n')
	} catch (error) {
		process.stderr.write(`${error.message}\n`)
		process.exitCode = 1
	}
} else if (process.env.SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT) {
	await activate(process.env.SEMANTIC_SEARCH_CSHARP_PLUGIN_ROOT)
}
