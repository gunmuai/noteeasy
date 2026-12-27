#!/usr/bin/env node
/**
 * Automated self-test for the NoteEasy DeepSeek Harness (DSH) native Cordis plugin.
 * Verifies manifest contract, Cordis tool registration, and real end-to-end tool execution.
 */

import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { apply, inject, name, PACKAGE_ROOT } from '../dsh/index.js'

const REPO_ROOT = resolve(fileURLToPath(new URL('..', import.meta.url)))
assert.equal(PACKAGE_ROOT, REPO_ROOT)

// 1. Validate DSH manifest contract (dsh.bundle + cordis.patch.yml + screenshots.json)
const pkg = JSON.parse(readFileSync(join(REPO_ROOT, 'package.json'), 'utf8'))
assert.equal(pkg.name, 'noteeasy')
assert.equal(pkg.dsh?.bundle?.patch, './cordis.patch.yml')
assert.ok(existsSync(join(REPO_ROOT, 'cordis.patch.yml')), 'cordis.patch.yml must exist')
assert.ok(readFileSync(join(REPO_ROOT, 'cordis.patch.yml'), 'utf8').includes('name: noteeasy'))

const screenshots = JSON.parse(readFileSync(join(REPO_ROOT, 'screenshots.json'), 'utf8'))
assert.ok(Array.isArray(screenshots) && screenshots.length >= 2)
for (const rel of screenshots) {
  assert.ok(existsSync(join(REPO_ROOT, rel)), `screenshot missing: ${rel}`)
}

// 2. Verify Cordis plugin exports & tool registration
assert.equal(name, 'noteeasy')
assert.deepEqual(inject, ['tools'])

const registered = new Map()
const mockCtx = {
  tools: {
    register(tool) {
      registered.set(tool.name, tool)
    },
  },
}
apply(mockCtx)

assert.deepEqual(
  [...registered.keys()].sort(),
  ['noteeasy_inspect', 'noteeasy_prepare_video', 'noteeasy_render_notes'],
)

// 3. Test noteeasy_inspect (schema + transcript pagination + doctor)
const inspect = registered.get('noteeasy_inspect')
const schemaRes = await inspect.execute({ action: 'schema' })
assert.equal(schemaRes.ok, true)
assert.ok(schemaRes.content.includes('knowledge_map'))

const tmp = mkdtempSync(join(tmpdir(), 'noteeasy-dsh-test-'))
try {
  const transcriptPath = join(tmp, 'transcript.txt')
  writeFileSync(
    transcriptPath,
    Array.from({ length: 12 }, (_, i) => `[00:${String(i).padStart(2, '0')}] line ${i + 1}`).join('\n'),
    'utf8',
  )
  const page = await inspect.execute({ action: 'transcript', path: transcriptPath, start_line: 4, max_lines: 5 })
  assert.equal(page.ok, true)
  assert.equal(page.start_line, 4)
  assert.equal(page.end_line, 8)
  assert.equal(page.has_more, true)

  const docRes = await inspect.execute({ action: 'doctor' })
  assert.equal(typeof docRes.python, 'object')
  assert.ok(docRes.python?.version || docRes.python?.executable)
  assert.ok('asr_diagnostics' in docRes)

  // 4. Test noteeasy_render_notes end-to-end (Word + PDF + validation)
  const render = registered.get('noteeasy_render_notes')
  const samplePath = join(REPO_ROOT, 'examples', 'sample_note_payload.json')
  const outDir = join(tmp, 'out')
  const renderRes = await render.execute({ payload_path: samplePath, out_dir: outDir, with_md: true })
  assert.equal(renderRes.ok, true)
  assert.ok(existsSync(renderRes.docx_path))
  assert.ok(existsSync(renderRes.pdf_path))
  assert.ok(existsSync(renderRes.md_path))
  assert.equal(renderRes.validation?.ok, true)

  // Verify output.render returns valid ToolTextBlock[]
  const blocks = render.output.render({}, renderRes)
  assert.equal(blocks[0]?.type, 'text')
  assert.ok(blocks[0]?.text.includes('.pdf'))

  console.log('DSH plugin self-test PASSED (3 tools registered, schema/transcript/doctor/render verified)')
} finally {
  rmSync(tmp, { recursive: true, force: true })
}
