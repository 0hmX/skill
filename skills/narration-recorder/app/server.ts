// Narration Recorder: a local teleprompter that records camera + mic one script block at a time.
// Takes stream to disk every second while recording, so a closed tab or crash never loses more than a second.
//
//   bun server.ts serve                          start the server (default)
//   bun server.ts add --name "My video" --script /abs/script.md [--slug my-video]
//   bun server.ts list | status <slug> | export <slug> | check <script> | open [slug] | stop
//
// Data lives in $NR_HOME (default ~/NarrationRecorder): projects.json plus projects/<slug>/takes/.
import { appendFile, mkdir, open, readdir, readFile, rename, rm, stat, writeFile } from 'node:fs/promises'
import { existsSync, openSync, statfsSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { homedir } from 'node:os'
import { basename, extname, isAbsolute, join, resolve } from 'node:path'
import { $ } from 'bun'

const here = import.meta.dir
const home = resolve(process.env.NR_HOME ?? join(homedir(), 'NarrationRecorder'))
const registryPath = join(home, 'projects.json')
const port = Number(process.env.NR_PORT ?? 5400)
const allowedHosts = new Set([`127.0.0.1:${port}`, `localhost:${port}`])
const base = `http://127.0.0.1:${port}`

type Project = { slug: string; name: string; scriptPath: string; takesDir: string; createdAt: string }
type Paragraph = { id: string; text: string }
type Block = { id: string; chapter: number; chapterTitle: string; visual: string; paragraphs: Paragraph[]; hash: string }
type Mark = { at: number; kind: 'fluff' | 'pause'; para?: string }
type Take = {
  file: string; durationMs: number; bytes: number; createdAt: string
  status: 'pending' | 'kept' | 'rejected'
  textHash: string; marks: Mark[]; warning?: string
}
type TakeIndex = Record<string, { takes: Take[]; chosen: string | null }>

// ---------- Projects ----------

async function loadProjects(): Promise<Project[]> {
  try {
    return JSON.parse(await readFile(registryPath, 'utf8')) as Project[]
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []
    throw new Error(`projects.json is damaged; fix it by hand (${registryPath})`)
  }
}

async function saveProjects(projects: Project[]): Promise<void> {
  await mkdir(home, { recursive: true })
  await atomicWrite(registryPath, JSON.stringify(projects, null, 2))
}

const slugify = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'project'

/** Registers a script as a project. The script stays where it is, so later edits show up in the recorder. */
async function addProject(name: string, scriptPath: string, slug?: string): Promise<Project> {
  if (!isAbsolute(scriptPath)) scriptPath = resolve(scriptPath)
  if (!existsSync(scriptPath)) throw new Error(`script not found: ${scriptPath}`)
  const blocks = await parseScript(scriptPath)
  if (!blocks.length) throw new Error('no narration found in that script (run `check` to see why)')
  const projects = await loadProjects()
  let wanted = slugify(slug ?? name)
  for (let n = 2; projects.some(p => p.slug === wanted); n++) wanted = `${slugify(slug ?? name)}-${n}`
  const project: Project = { slug: wanted, name, scriptPath, takesDir: join(home, 'projects', wanted, 'takes'), createdAt: new Date().toISOString() }
  await mkdir(project.takesDir, { recursive: true })
  projects.push(project)
  await saveProjects(projects)
  return project
}

async function getProject(slug: string): Promise<Project> {
  const project = (await loadProjects()).find(p => p.slug === slug)
  if (!project) throw Object.assign(new Error(`no project "${slug}"`), { status: 404 })
  return project
}

// ---------- Script parsing ----------

/**
 * Turns a script into blocks to record. Two formats are understood (see references/script-format.md):
 * - Marked: `**NARRATION 1.2:**` (or `**NARRATION:**`) starts a block; its paragraphs run until the next
 *   VISUAL cue, heading or `---`. Paragraphs may carry ids like `` `1.2.3` ``.
 * - Plain: every prose paragraph is its own block. Headings start chapters.
 * Visual cues (`**VISUAL:** …`), bracket notes (`[TERM: …]`), quotes, tables, code and HTML comments are never read aloud.
 */
async function parseScript(scriptPath: string): Promise<Block[]> {
  const text = await readFile(scriptPath, 'utf8')
  const lines = text.replace(/<!--[\s\S]*?-->/g, '').split('\n')
  const marked = lines.some(l => /^\*\*NARRATION( [\d.]+)?:\*\*\s*$/.test(l))
  const blocks: Block[] = []
  let chapter = 0, chapterCount = 0, chapterTitle = extname(scriptPath) === '.md' ? 'Intro' : basename(scriptPath)
  let visual = '', inVisual = false, fence = false, block: Block | null = null, para: string[] = []
  let skipped = false // a section that is metadata, not narration (e.g. "## Appendix", "## Revision log")
  const isNote = (l: string) => /^(\[.*\]\s*$|>|\||- \*\*|<)/.test(l.trim())

  const flush = () => {
    if (!para.length) return
    const raw = para.join(' ').trim()
    para = []
    if (!raw || skipped) return
    const tagged = /^`(\d+(?:\.\d+)+)`\s+(.*)$/.exec(raw)
    const body = tagged ? tagged[2] : raw
    if (marked) {
      if (!block) return
      block.paragraphs.push({ id: tagged?.[1] ?? `${block.id}.${block.paragraphs.length + 1}`, text: body })
    } else {
      const id = `${chapter}.${blocks.filter(b => b.chapter === chapter).length + 1}`
      blocks.push({ id, chapter, chapterTitle, visual, paragraphs: [{ id: tagged?.[1] ?? `${id}.1`, text: body }], hash: '' })
      visual = ''
    }
  }

  for (const line of lines) {
    if (line.trim().startsWith('```')) { flush(); fence = !fence; continue }
    if (fence) continue
    const heading = /^(#{1,3})\s+(.*)$/.exec(line)
    if (heading) {
      flush()
      block = null; inVisual = false; visual = ''
      const title = heading[2].trim()
      if (heading[1] === '#' && blocks.length === 0 && chapterCount === 0) { skipped = false; continue } // document title
      const numbered = /^(\d+)\.\s+(.*)$/.exec(title)
      if (heading[1] === '###') continue // sub-headings stay inside their chapter
      skipped = /^(appendix|revision log|production notes|notes|references|changelog)\b/i.test(title)
      if (!skipped) {
        chapterCount += 1
        chapter = numbered ? Number(numbered[1]) : chapterCount
        chapterTitle = numbered ? numbered[2] : title
      }
      continue
    }
    if (line.trim() === '---') { flush(); block = null; inVisual = false; continue }
    if (line.startsWith('**VISUAL:**')) {
      flush(); block = null
      visual = line.replace('**VISUAL:**', '').trim(); inVisual = true
      continue
    }
    if (inVisual) {
      if (line.trim() === '') inVisual = false
      else visual += ' ' + line.trim()
      continue
    }
    const header = /^\*\*NARRATION(?: ([\d.]+))?:\*\*\s*$/.exec(line)
    if (header) {
      flush()
      if (skipped) { block = null; continue }
      const id = header[1] && /^\d+\.\d+$/.test(header[1]) ? header[1] : `${chapter}.${blocks.filter(b => b.chapter === chapter).length + 1}`
      block = { id, chapter, chapterTitle, visual, paragraphs: [], hash: '' }
      blocks.push(block)
      continue
    }
    if (line.trim() === '') { flush(); continue }
    if (isNote(line)) { flush(); continue }
    if (/^\*\*[^*]+:\*\*/.test(line.trim()) && !marked) { flush(); continue } // "**Note:** …" style production notes
    para.push(line.trim())
  }
  flush()
  const kept = blocks.filter(b => b.paragraphs.length)
  // Duplicate ids would mix up takes, so later duplicates get a suffix-free fresh number.
  const seen = new Set<string>()
  for (const b of kept) {
    while (seen.has(b.id)) { const [c, n] = b.id.split('.').map(Number); b.id = `${c}.${n + 1}` }
    seen.add(b.id)
    b.hash = createHash('sha256').update(b.paragraphs.map(p => p.text).join('\n')).digest('hex').slice(0, 12)
  }
  return kept
}

// ---------- Takes ----------

const takeFile = /^take-(\d{3})\.(webm|mp4)$/
const indexPathOf = (p: Project) => join(p.takesDir, 'takes.json')

async function atomicWrite(path: string, data: string): Promise<void> {
  const temp = `${path}.tmp`
  const handle = await open(temp, 'w')
  await handle.writeFile(data)
  await handle.sync()
  await handle.close()
  await rename(temp, path)
}

/** A missing index is rebuilt from disk. A damaged one is an error and is never overwritten. */
async function loadIndex(p: Project): Promise<TakeIndex> {
  let text: string
  try { text = await readFile(indexPathOf(p), 'utf8') } catch { return rebuildIndex(p) }
  try { return JSON.parse(text) as TakeIndex } catch {
    throw new Error(`takes.json is damaged; fix or move it aside (${indexPathOf(p)}). No take was changed.`)
  }
}

async function rebuildIndex(p: Project): Promise<TakeIndex> {
  const index: TakeIndex = {}
  for (const dir of await readdir(p.takesDir).catch(() => [] as string[])) {
    if (!/^\d+\.\d+$/.test(dir)) continue
    const files = (await readdir(join(p.takesDir, dir))).filter(f => takeFile.test(f)).sort()
    if (!files.length) continue
    index[dir] = { takes: [], chosen: null }
    for (const file of files) {
      const info = await stat(join(p.takesDir, dir, file))
      index[dir].takes.push({ file, durationMs: Math.round((await probe(join(p.takesDir, dir, file))).duration * 1000), bytes: info.size, createdAt: info.mtime.toISOString(), status: 'kept', textHash: '', marks: [] })
    }
  }
  return index
}

const saveIndex = async (p: Project, index: TakeIndex) => { await mkdir(p.takesDir, { recursive: true }); await atomicWrite(indexPathOf(p), JSON.stringify(index, null, 2)) }

// One index write at a time, so two quick saves never race on takes.json.
let queue: Promise<unknown> = Promise.resolve()
function serial<T>(work: () => Promise<T>): Promise<T> {
  const next = queue.then(work, work)
  queue = next.catch(() => undefined)
  return next
}

const freeBytes = (dir: string) => { const fs = statfsSync(existsSync(dir) ? dir : home); return Number(fs.bavail) * Number(fs.bsize) }

async function probe(path: string): Promise<{ duration: number; streams: string[] }> {
  const out = await $`ffprobe -v error -show_entries format=duration:stream=codec_type -of json ${path}`.quiet().nothrow()
  if (out.exitCode !== 0) return { duration: 0, streams: [] }
  const json = JSON.parse(out.stdout.toString()) as { format?: { duration?: string }; streams?: { codec_type: string }[] }
  return { duration: Number(json.format?.duration ?? 0), streams: (json.streams ?? []).map(s => s.codec_type) }
}

/** The next take number comes from the directory, never from the index, so an existing take is never overwritten. */
async function nextTakeNumber(dir: string): Promise<number> {
  const names = await readdir(dir).catch(() => [] as string[])
  return names.reduce((max, name) => { const m = /^take-(\d{3})\./.exec(name); return m ? Math.max(max, Number(m[1])) : max }, 0) + 1
}

/**
 * Turns a raw browser recording into a clean take: video first, mono Opus audio, a real duration and seek index.
 * Chrome's raw WebM has neither, and its track order varies, which breaks joining takes. The raw file is kept unless
 * the clean one checks out.
 */
async function finishTake(dir: string, rawPath: string, info: { durationMs: number; marks: Mark[]; textHash: string }): Promise<Take> {
  await mkdir(dir, { recursive: true })
  const number = String(await nextTakeNumber(dir)).padStart(3, '0')
  const file = `take-${number}.webm`
  const raw = `take-${number}.raw.webm`
  await rename(rawPath, join(dir, raw))
  const out = join(dir, file)
  await (await open(out, 'wx')).close() // claim the name; fails rather than overwrite
  const remux = await $`ffmpeg -v error -y -i ${join(dir, raw)} -map 0:v:0 -map 0:a:0 -c:v copy -c:a libopus -b:a 160k -ac 1 -f webm ${out}`.quiet().nothrow()
  const checked = remux.exitCode === 0 ? await probe(out) : { duration: 0, streams: [] }
  const good = checked.streams[0] === 'video' && checked.streams.includes('audio') && checked.duration > 0
  let warning: string | undefined
  if (good && info.durationMs && Math.abs(checked.duration * 1000 - info.durationMs) > 1500) {
    warning = `length is ${checked.duration.toFixed(1)} s but the timer said ${(info.durationMs / 1000).toFixed(1)} s`
  }
  if (good) await rm(join(dir, raw), { force: true })
  else await rm(out, { force: true })
  const finalFile = good ? file : raw
  return {
    file: finalFile,
    durationMs: good ? Math.round(checked.duration * 1000) : info.durationMs,
    bytes: (await stat(join(dir, finalFile))).size,
    createdAt: new Date().toISOString(),
    status: 'pending',
    textHash: info.textHash,
    marks: info.marks,
    warning: good ? warning : `could not clean up the recording (${remux.stderr.toString().trim().slice(0, 200) || 'missing audio or video'}); raw file kept`,
  }
}

const partsDir = (p: Project, id: string) => join(p.takesDir, id, '.parts')
const safeId = (id: string) => /^\d+\.\d+$/.test(id)
const safeSession = (s: string) => /^[a-z0-9]{8,32}$/.test(s)
const safeFile = (f: string) => /^take-\d{3}(\.raw)?\.(webm|mp4)$/.test(f)

/** Leftover part files are takes whose tab closed or crashed before Stop; the page offers to save them. */
async function orphanParts(p: Project): Promise<{ id: string; session: string; bytes: number }[]> {
  const found: { id: string; session: string; bytes: number }[] = []
  for (const dir of await readdir(p.takesDir).catch(() => [] as string[])) {
    if (!safeId(dir)) continue
    for (const name of await readdir(partsDir(p, dir)).catch(() => [] as string[])) {
      const m = /^([a-z0-9]+)\.part$/.exec(name)
      if (m) found.push({ id: dir, session: m[1], bytes: (await stat(join(partsDir(p, dir), name))).size })
    }
  }
  return found
}

async function summary(p: Project) {
  const [blocks, index] = [await parseScript(p.scriptPath), await loadIndex(p)]
  const kept = blocks.filter(b => index[b.id]?.chosen)
  const words = (bs: Block[]) => bs.reduce((n, b) => n + b.paragraphs.reduce((m, x) => m + x.text.split(/\s+/).length, 0), 0)
  return {
    slug: p.slug, name: p.name, scriptPath: p.scriptPath, takesDir: p.takesDir,
    blocks: blocks.length, kept: kept.length,
    changedSinceTake: kept.filter(b => { const t = index[b.id].takes.find(x => x.file === index[b.id].chosen); return t?.textHash && t.textHash !== b.hash }).map(b => b.id),
    missing: blocks.filter(b => !index[b.id]?.chosen).map(b => b.id),
    minutesLeft: Math.round(words(blocks.filter(b => !index[b.id]?.chosen)) / 150),
  }
}

/** Writes the edit list: chosen takes in script order, start times in the joined file, and what is missing. */
async function exportTakes(p: Project): Promise<{ dir: string; recorded: number; missing: string[] }> {
  const [blocks, index] = [await parseScript(p.scriptPath), await loadIndex(p)]
  const dir = join(p.takesDir, 'export')
  await mkdir(dir, { recursive: true })
  const rows = ['block,start_s,duration_s,file,script_changed,marks,first_words,visual']
  const list: string[] = []
  const missing: string[] = []
  const quote = (s: string) => `"${s.replaceAll('"', '""')}"`
  let start = 0
  for (const b of blocks) {
    const entry = index[b.id]
    const take = entry?.takes.find(t => t.file === entry.chosen)
    if (!take) { missing.push(b.id); continue }
    const path = join(p.takesDir, b.id, take.file)
    const seconds = take.durationMs / 1000
    list.push(`file '${path.replaceAll("'", "'\\''")}'`, `duration ${seconds.toFixed(3)}`)
    const marks = take.marks.map(m => `${m.kind}@${(m.at / 1000).toFixed(1)}s${m.para ? ` ${m.para}` : ''}`).join(' ')
    rows.push([b.id, start.toFixed(3), seconds.toFixed(3), quote(path), take.textHash && take.textHash !== b.hash ? 'yes' : '', quote(marks), quote((b.paragraphs[0]?.text ?? '').slice(0, 80)), quote(b.visual.slice(0, 200))].join(','))
    start += seconds
  }
  await writeFile(join(dir, 'chosen-takes.txt'), list.join('\n') + '\n')
  await writeFile(join(dir, 'blocks.csv'), rows.join('\n') + '\n')
  await writeFile(join(dir, 'missing.txt'), missing.join('\n') + '\n')
  return { dir, recorded: blocks.length - missing.length, missing }
}

// ---------- HTTP ----------

const json = (body: unknown, status = 200) => Response.json(body, { status, headers: { 'Cross-Origin-Resource-Policy': 'same-origin' } })

async function handle(request: Request, server: { stop(): void }): Promise<Response> {
  // Only this page may talk to the server: blocks DNS rebinding and other sites posting junk.
  if (!allowedHosts.has(request.headers.get('host') ?? '')) return new Response('forbidden', { status: 403 })
  const origin = request.headers.get('origin')
  if (origin && !allowedHosts.has(new URL(origin).host)) return new Response('forbidden', { status: 403 })
  if (request.method !== 'GET' && !origin) return new Response('forbidden', { status: 403 })

  const url = new URL(request.url)
  const parts = url.pathname.split('/').filter(Boolean)
  if (url.pathname === '/') return new Response(Bun.file(join(here, 'index.html')), { headers: { 'content-type': 'text/html; charset=utf-8' } })
  if (url.pathname === '/icon.svg') return new Response(Bun.file(join(here, 'icon.svg')), { headers: { 'content-type': 'image/svg+xml' } })

  if (url.pathname === '/api/projects') {
    if (request.method === 'GET') return json({ projects: await loadProjects(), home })
    if (request.method === 'POST') {
      const form = await request.formData()
      const name = String(form.get('name') ?? '').trim()
      if (!name) return json({ error: 'give the project a name' }, 400)
      let scriptPath = String(form.get('scriptPath') ?? '').trim().replace(/^~(?=\/)/, homedir())
      const upload = form.get('script')
      if (upload instanceof File && upload.size) {
        // An uploaded script is copied into the project folder, since the browser can't tell us its real path.
        const dir = join(home, 'projects', slugify(name) + '-' + Date.now().toString(36))
        await mkdir(dir, { recursive: true })
        scriptPath = join(dir, upload.name.replace(/[^\w.-]/g, '_') || 'script.md')
        await writeFile(scriptPath, new Uint8Array(await upload.arrayBuffer()))
      }
      if (!scriptPath) return json({ error: 'paste the script path or upload the script file' }, 400)
      return json(await addProject(name, scriptPath))
    }
  }
  if (url.pathname === '/api/shutdown' && request.method === 'POST') {
    setTimeout(() => { server.stop(); process.exit(0) }, 100)
    return json({ ok: true })
  }

  // Everything else is per project: /api/p/:slug/...
  if (parts[0] !== 'api' || parts[1] !== 'p' || !parts[2]) return new Response('not found', { status: 404 })
  const p = await getProject(parts[2])
  const [kind, id, a, b] = parts.slice(3)

  if (kind === 'state' && request.method === 'GET') {
    return json({ project: p, blocks: await parseScript(p.scriptPath), takes: await loadIndex(p), orphans: await orphanParts(p), freeBytes: freeBytes(p.takesDir) })
  }
  if (kind === 'export' && request.method === 'POST') return json(await exportTakes(p))
  if (!id || !safeId(id)) return new Response('not found', { status: 404 })
  const block = (await parseScript(p.scriptPath)).find(x => x.id === id)
  const dir = join(p.takesDir, id)

  // POST part/:id/:session appends one recorded chunk to the take's part file.
  if (kind === 'part' && request.method === 'POST' && a && safeSession(a) && !b) {
    if (!block) return json({ error: 'unknown block' }, 404)
    if (!/^video\/(webm|mp4)\b/.test(request.headers.get('content-type') ?? '')) return json({ error: 'bad type' }, 415)
    if (freeBytes(p.takesDir) < 200e6) return json({ error: 'disk almost full' }, 507)
    const chunk = new Uint8Array(await request.arrayBuffer())
    const offset = Number(request.headers.get('x-offset') ?? -1)
    await mkdir(partsDir(p, id), { recursive: true })
    const path = join(partsDir(p, id), `${a}.part`)
    const size = (await stat(path).catch(() => ({ size: 0 }))).size
    // Retried chunks are idempotent: one already appended is acknowledged, a gap is refused.
    if (offset >= 0 && offset < size) return json({ size })
    if (offset >= 0 && offset > size) return json({ error: `gap: have ${size}, got offset ${offset}`, size }, 409)
    await appendFile(path, chunk)
    return json({ size: size + chunk.length, freeBytes: freeBytes(p.takesDir) })
  }
  // POST part/:id/:session/finish turns the part file into a pending take.
  if (kind === 'part' && request.method === 'POST' && a && safeSession(a) && b === 'finish') {
    const body = (await request.json()) as { durationMs?: number; marks?: Mark[]; textHash?: string; bytes?: number }
    const path = join(partsDir(p, id), `${a}.part`)
    const size = (await stat(path)).size
    if (body.bytes !== undefined && body.bytes !== size) return json({ error: `server has ${size} of ${body.bytes} bytes`, size }, 409)
    const take = await serial(async () => {
      const index = await loadIndex(p)
      const saved = await finishTake(dir, path, { durationMs: body.durationMs ?? 0, marks: body.marks ?? [], textHash: body.textHash ?? block?.hash ?? '' })
      ;(index[id] ??= { takes: [], chosen: null }).takes.push(saved)
      await saveIndex(p, index)
      return saved
    })
    return json({ ...take, freeBytes: freeBytes(p.takesDir) })
  }
  if (kind === 'part' && request.method === 'DELETE' && a && safeSession(a)) {
    await rm(join(partsDir(p, id), `${a}.part`), { force: true })
    return json({ ok: true })
  }
  if (kind === 'takes' && a && safeFile(a)) {
    const path = join(dir, a)
    if (request.method === 'GET') { await stat(path); return new Response(Bun.file(path), { headers: { 'Cross-Origin-Resource-Policy': 'same-origin' } }) }
    // PUT takes/:id/:file/keep | reject | choose. Nothing is deleted here.
    if (request.method === 'PUT' && (b === 'keep' || b === 'reject' || b === 'choose')) {
      await serial(async () => {
        const index = await loadIndex(p)
        const entry = index[id]
        const take = entry?.takes.find(t => t.file === a)
        if (!entry || !take) throw new Error('no such take')
        if (b === 'reject') { take.status = 'rejected'; if (entry.chosen === a) entry.chosen = null }
        else { take.status = 'kept'; entry.chosen = a }
        await saveIndex(p, index)
      })
      return json({ ok: true })
    }
    // DELETE removes a take's file for good (the page asks first).
    if (request.method === 'DELETE') {
      await serial(async () => {
        const index = await loadIndex(p)
        const entry = index[id]
        if (!entry) return
        entry.takes = entry.takes.filter(t => t.file !== a)
        if (entry.chosen === a) entry.chosen = null
        await rm(path, { force: true })
        await saveIndex(p, index)
      })
      return json({ ok: true })
    }
  }
  return new Response('not found', { status: 404 })
}

async function serve() {
  await mkdir(home, { recursive: true })
  const server = Bun.serve({
    hostname: '127.0.0.1',
    port,
    maxRequestBodySize: 64 * 1024 * 1024,
    async fetch(request) {
      try { return await handle(request, server) } catch (error) {
        const status = (error as { status?: number }).status ?? 500
        return json({ error: error instanceof Error ? error.message : String(error) }, status)
      }
    },
  })
  console.log(`Narration Recorder on ${base}  (data: ${home})`)
}

const running = async () => fetch(`${base}/api/projects`).then(r => r.ok).catch(() => false)

// ---------- CLI ----------

const [command = 'serve', ...rest] = process.argv.slice(2)
const flag = (name: string) => { const i = rest.indexOf(`--${name}`); return i >= 0 ? rest[i + 1] : undefined }

switch (command) {
  case 'serve':
    await serve()
    break
  case 'add': {
    const name = flag('name'), script = flag('script')
    if (!name || !script) { console.error('usage: add --name "My video" --script /abs/path/script.md [--slug my-video]'); process.exit(2) }
    const project = await addProject(name, script, flag('slug'))
    const blocks = await parseScript(project.scriptPath)
    console.log(JSON.stringify({ ...project, blocks: blocks.length, url: `${base}/?project=${project.slug}` }, null, 2))
    break
  }
  case 'list':
    console.log(JSON.stringify(await Promise.all((await loadProjects()).map(summary)), (k, v) => (k === 'missing' ? undefined : v), 2))
    break
  case 'status':
    console.log(JSON.stringify(await summary(await getProject(rest[0] ?? '')), null, 2))
    break
  case 'export':
    console.log(JSON.stringify(await exportTakes(await getProject(rest[0] ?? '')), null, 2))
    break
  case 'check': {
    const path = resolve(rest[0] ?? '')
    const blocks = await parseScript(path)
    const words = blocks.reduce((n, b) => n + b.paragraphs.reduce((m, p) => m + p.text.split(/\s+/).length, 0), 0)
    console.log(`${blocks.length} blocks, ${blocks.reduce((n, b) => n + b.paragraphs.length, 0)} paragraphs, ${words} words (~${Math.round(words / 150)} min at 150 wpm)`)
    for (const b of blocks.slice(0, Number(flag('show') ?? 8))) console.log(`  ${b.id.padEnd(6)} [${b.chapterTitle.slice(0, 30)}] ${b.paragraphs[0].text.slice(0, 90)}`)
    break
  }
  case 'open': {
    if (!(await running())) {
      // A new session (detached) so the server outlives the launcher; macOS kills an app's process group when it exits.
      await mkdir(home, { recursive: true })
      const log = openSync(join(home, 'server.log'), 'a')
      spawn(process.execPath, [join(here, 'server.ts'), 'serve'], { detached: true, stdio: ['ignore', log, log], env: process.env }).unref()
      for (let i = 0; i < 40 && !(await running()); i++) await Bun.sleep(150)
    }
    await $`open ${`${base}/${rest[0] ? `?project=${rest[0]}` : ''}`}`.nothrow()
    process.exit(0)
  }
  case 'stop':
    await fetch(`${base}/api/shutdown`, { method: 'POST', headers: { origin: base } }).catch(() => undefined)
    console.log('stopped')
    break
  default:
    console.error(`unknown command "${command}". Commands: serve, add, list, status, export, check, open, stop`)
    process.exit(2)
}
