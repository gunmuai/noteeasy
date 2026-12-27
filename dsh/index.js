/**
 * DeepSeek Harness (DSH) native Cordis plugin for NoteEasy.
 *
 * Zero external npm dependencies and zero build step — bridges directly to the
 * bundled NoteEasy Python pipeline (`scripts/*.py`) so DSH models (including
 * text-only models like DeepSeek-V3 / R1) can turn Bilibili, YouTube, and
 * university MOOC links into concise Word (.docx) + bookmarked PDF (.pdf) notes
 * using FFmpeg HTTP Range remote frame extraction without downloading full videos.
 */

import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
export const PACKAGE_ROOT = resolve(__dirname, '..')
const SCRIPTS_DIR = join(PACKAGE_ROOT, 'scripts')
const REFERENCES_DIR = join(PACKAGE_ROOT, 'references')

export const name = 'noteeasy'
export const inject = ['tools']

let cachedPythonSpec = null

/**
 * Resolve a working Python 3.10+ interpreter across Windows, macOS, and Linux.
 * Honors `config.pythonPath` and `NOTEEASY_PYTHON` first; on Windows prefers `py -3`
 * to avoid the Windows Store `python.exe` stub.
 */
export function resolvePythonCommand(customPythonPath) {
  const override = (customPythonPath || process.env.NOTEEASY_PYTHON || '').trim()
  if (override) {
    return { command: override, prefixArgs: [] }
  }
  if (cachedPythonSpec) {
    return cachedPythonSpec
  }

  const candidates =
    process.platform === 'win32'
      ? [
          { command: 'py', prefixArgs: ['-3'] },
          { command: 'python', prefixArgs: [] },
          { command: 'python3', prefixArgs: [] },
        ]
      : [
          { command: 'python3', prefixArgs: [] },
          { command: 'python', prefixArgs: [] },
        ]

  for (const cand of candidates) {
    const res = spawnSync(cand.command, [...cand.prefixArgs, '-c', 'import sys; print(sys.version_info[:2])'], {
      encoding: 'utf8',
      timeout: 5000,
      windowsHide: true,
    })
    if (res.status === 0 && (res.stdout || '').includes('(')) {
      cachedPythonSpec = cand
      return cand
    }
  }

  return process.platform === 'win32'
    ? { command: 'py', prefixArgs: ['-3'] }
    : { command: 'python3', prefixArgs: [] }
}

/**
 * Run a bundled NoteEasy Python script and parse its JSON stdout.
 */
export function runPythonScript(scriptName, args, { pythonPath, timeoutMs = 240_000, signal } = {}) {
  const scriptPath = join(SCRIPTS_DIR, scriptName)
  if (!existsSync(scriptPath)) {
    return Promise.reject(new Error(`NoteEasy script not found: ${scriptPath}`))
  }

  const py = resolvePythonCommand(pythonPath)
  const fullArgs = [...py.prefixArgs, scriptPath, ...args]

  return new Promise((resolvePromise, rejectPromise) => {
    let settled = false
    const stdoutChunks = []
    const stderrChunks = []

    const child = spawn(py.command, fullArgs, {
      cwd: PACKAGE_ROOT,
      env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
      windowsHide: true,
    })

    const onAbort = () => {
      if (!settled) {
        settled = true
        try {
          child.kill()
        } catch {
          // ignore kill errors
        }
        rejectPromise(new Error(`noteeasy ${scriptName} aborted by caller`))
      }
    }

    if (signal) {
      if (signal.aborted) {
        onAbort()
        return
      }
      signal.addEventListener('abort', onAbort, { once: true })
    }

    const timer = setTimeout(() => {
      if (!settled) {
        settled = true
        try {
          child.kill()
        } catch {
          // ignore
        }
        rejectPromise(new Error(`noteeasy ${scriptName} timed out after ${Math.round(timeoutMs / 1000)}s`))
      }
    }, timeoutMs)

    child.stdout.on('data', (chunk) => stdoutChunks.push(chunk))
    child.stderr.on('data', (chunk) => stderrChunks.push(chunk))

    child.on('error', (err) => {
      clearTimeout(timer)
      if (signal) signal.removeEventListener('abort', onAbort)
      if (!settled) {
        settled = true
        rejectPromise(
          new Error(
            `Failed to start Python (${py.command}): ${err.message}. ` +
              `Install Python 3.10+ and run: pip install -r "${join(PACKAGE_ROOT, 'requirements.txt')}"`,
          ),
        )
      }
    })

    child.on('close', (code) => {
      clearTimeout(timer)
      if (signal) signal.removeEventListener('abort', onAbort)
      if (settled) return
      settled = true

      const stdout = Buffer.concat(stdoutChunks).toString('utf8').trim()
      const stderr = Buffer.concat(stderrChunks).toString('utf8').trim()

      if (stdout) {
        try {
          const parsed = JSON.parse(stdout)
          resolvePromise({ exitCode: code ?? 0, data: parsed, stderr })
          return
        } catch {
          // fall through to structured error
        }
      }

      if (code !== 0) {
        const hint =
          stderr.includes('ModuleNotFoundError') || stderr.includes('No module named')
            ? ` Run: pip install -r "${join(PACKAGE_ROOT, 'requirements.txt')}"`
            : ''
        rejectPromise(
          new Error(`noteeasy ${scriptName} failed (exit ${code}): ${(stderr || stdout).slice(0, 600)}${hint}`),
        )
        return
      }

      resolvePromise({ exitCode: 0, data: { ok: true, raw_output: stdout }, stderr })
    })
  })
}

function formatJsonResult(value) {
  return [{ type: 'text', text: JSON.stringify(value, null, 2) }]
}

/**
 * Build the 3 NoteEasy DSH tool definitions (kept compact to minimize per-turn token overhead).
 */
export function createTools(config = {}) {
  const pythonPath = config.pythonPath

  const prepareVideoTool = {
    name: 'noteeasy_prepare_video',
    description:
      'Prepare an online lecture video (Bilibili, YouTube, university MOOC, or direct .mp4/.m3u8) for NoteEasy study notes in one call: ' +
      'probes stream & subtitles, runs FFmpeg HTTP Range remote keyframe extraction (zero full-video download), caches by video ID for resume, ' +
      'builds a labeled contact sheet (contact_sheet.jpg), compresses long transcripts into transcript_digest.md, and optionally extracts offline RapidOCR text ' +
      '(enable_ocr defaults to true so text-only models like DeepSeek can read slides/chalkboards directly). ' +
      'Set list_pages=true for multi-part Bilibili collections, or time_range="10:00-25:00" to slice a long lecture.',
    parameters: {
      type: 'object',
      properties: {
        url: {
          type: 'string',
          description: 'Online lecture URL (Bilibili, YouTube, university MOOC, or direct .mp4/.m3u8).',
        },
        time_range: {
          type: 'string',
          description: 'Optional lecture slice such as "10:00-25:00" to process only a segment.',
        },
        timestamps: {
          type: 'string',
          description: 'Optional comma-separated explicit timestamps (e.g. "01:20,05:45,12:30").',
        },
        enable_ocr: {
          type: 'boolean',
          description: 'Run offline RapidOCR on extracted keyframes (default true, ideal for DeepSeek / text-only models).',
        },
        auto_asr: {
          type: 'boolean',
          description: 'Pull tiny low-bitrate audio stream for ASR transcription when the video has no subtitles (default false).',
        },
        list_pages: {
          type: 'boolean',
          description: 'List all episodes of a multi-part Bilibili video without extracting frames (default false).',
        },
        stream_url: {
          type: 'string',
          description: 'Optional direct .m3u8/.mp4 media stream URL captured from a dynamic MOOC page.',
        },
        force_refresh: {
          type: 'boolean',
          description: 'Bypass staged video cache and re-probe/re-extract (default false).',
        },
        out_dir: {
          type: 'string',
          description: 'Optional custom cache/work directory.',
        },
      },
      required: ['url'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'object', additionalProperties: true },
      render: (_args, value) => formatJsonResult(value),
    },
    timeoutMs: 300_000,
    isConcurrencySafe: () => true,
    presentCall: (args) => ({
      card: 'generic',
      title: args?.list_pages ? 'noteeasy: list episodes' : 'noteeasy: prepare video',
      kind: 'read',
      rawInput: args,
    }),
    async execute(args, exec) {
      if (typeof args?.url !== 'string' || !args.url.trim()) {
        throw new Error('noteeasy_prepare_video requires a non-empty "url".')
      }

      if (args.list_pages) {
        const res = await runPythonScript('probe_video.py', ['--url', args.url.trim(), '--list-pages'], {
          pythonPath,
          timeoutMs: 60_000,
          signal: exec?.signal,
        })
        return res.data
      }

      const cliArgs = ['--url', args.url.trim()]
      if (args.enable_ocr !== false) cliArgs.push('--ocr')
      if (args.auto_asr) cliArgs.push('--auto-asr')
      if (args.time_range) cliArgs.push('--range', String(args.time_range))
      if (args.timestamps) cliArgs.push('--timestamps', String(args.timestamps))
      if (args.stream_url) cliArgs.push('--stream-url', String(args.stream_url))
      if (args.force_refresh) cliArgs.push('--force-refresh')
      if (args.out_dir) cliArgs.push('--out-dir', String(args.out_dir))

      const res = await runPythonScript('prepare_video.py', cliArgs, {
        pythonPath,
        timeoutMs: 280_000,
        signal: exec?.signal,
      })
      return res.data
    },
  }

  const inspectTool = {
    name: 'noteeasy_inspect',
    description:
      'Inspect NoteEasy workspace resources without bloating context: ' +
      '(1) action="transcript": read a specific line window of transcript.txt or transcript_digest.md; ' +
      '(2) action="schema": read the note_payload.json schema and anti-redundancy writing rules; ' +
      '(3) action="validate": run zero-token LaTeX/image/timestamp quality validation on note_payload.json; ' +
      '(4) action="doctor": diagnose Python, FFmpeg, PDF renderer, RapidOCR, and optional ASR readiness.',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['transcript', 'schema', 'validate', 'doctor'],
          description: 'Inspection action to execute.',
        },
        path: {
          type: 'string',
          description: 'File path (required for action="transcript" or action="validate").',
        },
        start_line: {
          type: 'integer',
          minimum: 1,
          description: '1-indexed starting line for action="transcript" (default 1).',
        },
        max_lines: {
          type: 'integer',
          minimum: 1,
          maximum: 400,
          description: 'Max lines to return for action="transcript" (default 120).',
        },
        install_missing: {
          type: 'boolean',
          description: 'When action="doctor", attempt to install missing core Python packages (default false).',
        },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'object', additionalProperties: true },
      render: (_args, value) => formatJsonResult(value),
    },
    timeoutMs: 90_000,
    isConcurrencySafe: () => true,
    presentCall: (args) => ({
      card: 'generic',
      title: `noteeasy: ${args?.action || 'inspect'}`,
      kind: 'read',
      rawInput: args,
    }),
    async execute(args, exec) {
      const action = args?.action
      if (action === 'schema') {
        const schemaPath = join(REFERENCES_DIR, 'note-schema.md')
        const content = readFileSync(schemaPath, 'utf8')
        return { ok: true, schema_path: schemaPath, content }
      }

      if (action === 'transcript') {
        if (!args?.path || !existsSync(args.path)) {
          return { ok: false, error: `Transcript file not found: ${args?.path || ''}` }
        }
        const lines = readFileSync(args.path, 'utf8').split(/\r?\n/)
        const start = Math.max(1, Number(args.start_line || 1))
        const maxLines = Math.min(400, Math.max(1, Number(args.max_lines || 120)))
        const slice = lines.slice(start - 1, start - 1 + maxLines)
        return {
          ok: true,
          path: resolve(args.path),
          total_lines: lines.length,
          start_line: start,
          end_line: start + slice.length - 1,
          has_more: start - 1 + slice.length < lines.length,
          content: slice.join('\n'),
        }
      }

      if (action === 'validate') {
        if (!args?.path || !existsSync(args.path)) {
          return { ok: false, error: `Payload JSON file not found: ${args?.path || ''}` }
        }
        const res = await runPythonScript('validate_notes.py', ['--input', resolve(args.path)], {
          pythonPath,
          timeoutMs: 30_000,
          signal: exec?.signal,
        })
        return res.data
      }

      if (action === 'doctor') {
        const cliArgs = ['--json']
        if (args.install_missing) cliArgs.push('--install')
        const res = await runPythonScript('doctor.py', cliArgs, {
          pythonPath,
          timeoutMs: 90_000,
          signal: exec?.signal,
        })
        return res.data
      }

      throw new Error(`Unsupported action: ${String(action)}`)
    },
  }

  const renderNotesTool = {
    name: 'noteeasy_render_notes',
    description:
      'Validate and render structured study notes into editable Word (.docx) + print-grade bookmarked PDF (.pdf) + optional Markdown (.md). ' +
      'Accepts either an existing payload_path (note_payload.json) OR an inline payload object (automatically saved before rendering). ' +
      'Runs zero-token LaTeX/image/timestamp validation automatically before rendering.',
    parameters: {
      type: 'object',
      properties: {
        payload_path: {
          type: 'string',
          description: 'Path to an existing note_payload.json file (mutually optional with payload).',
        },
        payload: {
          type: 'object',
          description: 'Inline note_payload JSON object (title, knowledge_map, sections, quiz). Saved to disk automatically.',
          additionalProperties: true,
        },
        out_dir: {
          type: 'string',
          description: 'Optional output directory. Omit to use NOTEEASY_OUTPUT_DIR or local default output dir.',
        },
        basename: {
          type: 'string',
          description: 'Optional output filename stem without extension.',
        },
        with_md: {
          type: 'boolean',
          description: 'Also export Obsidian/Notion-friendly Markdown (.md) (default false).',
        },
        no_quiz: {
          type: 'boolean',
          description: 'Omit the end-of-note self-test quiz section (default false).',
        },
        strict: {
          type: 'boolean',
          description: 'Abort rendering if zero-token validation reports hard errors (default false).',
        },
        render_preview: {
          type: 'boolean',
          description: 'Also generate preview_sheet.png for visual inspection (default false).',
        },
        skip_if_fresh: {
          type: 'boolean',
          description: 'Skip re-rendering if output .docx and .pdf are newer than payload_path (default false).',
        },
      },
      additionalProperties: false,
    },
    output: {
      schema: { type: 'object', additionalProperties: true },
      render: (_args, value) => formatJsonResult(value),
    },
    timeoutMs: 120_000,
    isConcurrencySafe: () => false,
    presentCall: (args) => ({
      card: 'generic',
      title: 'noteeasy: render Word & PDF notes',
      kind: 'write',
      rawInput: args?.payload ? { ...args, payload: `[inline object: ${args.payload.title || 'notes'}]` } : args,
    }),
    async execute(args, exec) {
      let inputPath = args?.payload_path ? resolve(String(args.payload_path)) : ''

      if (!inputPath && args?.payload && typeof args.payload === 'object') {
        const targetDir = args.out_dir ? resolve(String(args.out_dir)) : join(tmpdir(), 'noteeasy-dsh-payloads')
        mkdirSync(targetDir, { recursive: true })
        inputPath = join(targetDir, `note_payload_${Date.now()}.json`)
        writeFileSync(inputPath, JSON.stringify(args.payload, null, 2), 'utf8')
      }

      if (!inputPath || !existsSync(inputPath)) {
        throw new Error('noteeasy_render_notes requires either an existing "payload_path" or an inline "payload" object.')
      }

      const cliArgs = ['--input', inputPath]
      if (args.out_dir) cliArgs.push('--out-dir', resolve(String(args.out_dir)))
      if (args.basename) cliArgs.push('--basename', String(args.basename))
      if (args.with_md) cliArgs.push('--with-md')
      if (args.no_quiz) cliArgs.push('--no-quiz')
      if (args.strict) cliArgs.push('--strict')
      if (args.render_preview) cliArgs.push('--render-preview')
      if (args.skip_if_fresh) cliArgs.push('--skip-if-fresh')

      const res = await runPythonScript('render_notes.py', cliArgs, {
        pythonPath,
        timeoutMs: 110_000,
        signal: exec?.signal,
      })
      return res.data
    },
  }

  return [prepareVideoTool, inspectTool, renderNotesTool]
}

export function apply(ctx, config = {}) {
  const tools = createTools(config)
  for (const tool of tools) {
    try {
      ctx.tools.register(tool)
    } catch (error) {
      console.error(`[noteeasy] ${tool.name} registration skipped: ${error}`)
    }
  }
}
