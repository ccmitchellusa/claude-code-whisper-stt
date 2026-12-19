import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

import type { SttStatus } from '../types'

const PROJECT = '/work/claude-code-whisper-stt'
const SCRIPT = `${PROJECT}/bin/ll-stt`

const PANE = {
  plugin: 'whisper-voice-input',
  component: 'Pane',
  requestId: 'voice-input',
  surface: 'terminal',
  props: {
    title: 'Voice Input',
    isFocused: true,
    bodyColumns: 120,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const STATUS: SttStatus = {
  model: 'base.en',
  model_installed: true,
  language: 'en',
  mode: 'draft',
  listen_until: 'silence',
  max_seconds: 30,
  silence_seconds: 1.5,
  recorder: 'ffmpeg',
  input_device: 'default',
  whisper_cli: '/opt/homebrew/bin/whisper-cli',
  whisper_server: '/opt/homebrew/bin/whisper-server',
  server: 'up',
  server_backend: 'whisper-server',
  endpoint: 'http://127.0.0.1:5112/v1/audio/transcriptions',
  listening: false,
  tts_policy: 'stop',
  tts_lock: { held: false, host: '' },
  barge_in: 'pause',
  wake: 'wake',
  wake_words: ['nybble', 'nibble', 'claude'],
  wake_hint: "The assistant's name is Nybble.",
  controls: { hush: ['hush', 'shh', 'shush', 'quiet'], mute: ['mute'], unmute: ['unmute'], volume_down: ['volume down', 'quieter'], volume_up: ['volume up', 'louder'] },
  config: '/home/me/.config/ll-stt/config.sh',
  data_dir: '/home/me/.local/share/ll-stt',
  models: [
    { name: 'tiny.en', mb: 78, english_only: true, license: 'MIT', description: 'tiny', installed: true, active: false },
    { name: 'base.en', mb: 148, english_only: true, license: 'MIT', description: 'base', installed: true, active: true },
  ],
}

type Result = { exitCode: number; stdout: string; stderr: string }

// The engine beneath the plugin: nothing runs for real, every process and prompt call is answered here.
function world(on: On, opts: { status?: SttStatus; listen?: Result; box?: { text: string; cursor: number }; piper?: boolean } = {}) {
  const runs: string[] = []
  const fills: { text: string; mode?: string }[] = []
  const submits: string[] = []
  const opened: { id: string; title?: string }[] = []
  const files: Record<string, string> = {}
  const writes: string[] = []
  const statuses: (string | undefined)[] = []
  let panes: { id: string; title: string; isShown: boolean; isFocused: boolean; isPlaced: boolean }[] = []
  const listen = opts.listen ?? { exitCode: 0, stdout: JSON.stringify({ text: 'run the tests', model: 'base.en' }), stderr: '' }
  let release: (() => void) | null = null
  const held = { current: false }

  on('process.run', async (_, e) => {
    const base = { isStdoutTruncated: false, isStderrTruncated: false }
    if (e.argv[0] === 'test') return { value: { ...base, exitCode: 1, stdout: '', stderr: '' } }
    if (e.argv[0] === 'bash' && e.argv[1] === SCRIPT) runs.push(e.argv.slice(2).join(' '))
    const cmd = e.argv[2]
    if (cmd === 'status') return { value: { ...base, exitCode: 0, stdout: JSON.stringify(opts.status ?? STATUS), stderr: '' } }
    if (cmd === 'handsfree') {
      const on = e.argv[3] === 'on'
      const state = on ? HF_ON : { ...HF_ON, on: false, state: 'off', reason: 'stopped' }
      files[`${RUN}/handsfree.json`] = JSON.stringify(state)
      return { value: { ...base, exitCode: 0, stdout: JSON.stringify(on ? state : { stopped: true }), stderr: '' } }
    }
    if (cmd === 'wake-words') {
      const bad = e.argv[3] === 'a'
      const out = bad ? { error: { code: 'usage', message: "invalid wake word 'a'" } } : { wake_words: e.argv[3]!.split(',').map(w => w.trim().toLowerCase()), handsfree: 'restarted' }
      return { value: { ...base, exitCode: bad ? 2 : 0, stdout: JSON.stringify(out), stderr: '' } }
    }
    if (cmd === 'wake-test') {
      const text = e.argv[3]!
      const ok = /^nybble\b/i.test(text)
      const out = { accepted: ok, delivered: ok ? 'This is a test.' : '', reason: ok ? 'delivered' : 'no wake word', mode: 'wake' }
      return { value: { ...base, exitCode: 0, stdout: JSON.stringify(out), stderr: '' } }
    }
    if (cmd === 'listen') {
      // Held open until the test sends `stop`, the way a real recording runs until a pause.
      if (held.current) await new Promise<void>(resolve => { release = resolve })
      return { value: { ...base, ...listen } }
    }
    if (cmd === 'stop' && release) {
      release()
      release = null
    }
    return { value: { ...base, exitCode: 0, stdout: `ok ${e.argv.slice(2).join(' ')}\n`, stderr: '' } }
  })
  on('process.hookEnv', () => ({ value: {} }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  const piperRuns: string[] = []
  on('command.list', () => ({ value: (opts.piper ? [{ name: 'voice-panel', description: 'Voice', source: 'plugin' }] : []) as any }))
  on('command.run', { command: 'voice-panel' } as any, (_, e: any) => {
    piperRuns.push(e.command)
    return { text: 'Voice pane opened.' } as any
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('ui.status', (_, e: any) => {
    statuses.push(e.text)
    return { value: undefined }
  })
  on('ui.panes', () => ({ value: panes }))
  on('ui.open', (_, e) => {
    opened.push({ id: e.id, title: e.title })
    panes = [{ id: e.id, title: e.title ?? e.id, isShown: true, isFocused: true, isPlaced: true }]
    return { value: { isPlaced: true } }
  })
  on('prompt.read', () => ({ value: opts.box ?? { text: '', cursor: 0 } }))
  on('fs.read', (_, e: any) => {
    if (!(e.path in files)) throw new Error(`ENOENT ${e.path}`)
    return { value: files[e.path] as string }
  })
  on('fs.write', (_, e: any) => {
    files[e.path] = e.text ?? ''
    writes.push(e.path)
    return { value: undefined }
  })
  on('fs.list', (_, e: any) => {
    const dir = e.path.replace(/\/$/, '') + '/'
    const names = Object.keys(files).filter(p => p.startsWith(dir) && !p.slice(dir.length).includes('/'))
    return { value: names.map(p => ({ name: p.slice(dir.length), kind: 'file', size: (files[p] ?? '').length, mtimeMs: 0, isLink: false })) as any }
  })
  on('prompt.fill', (_, e) => {
    fills.push({ text: e.text, mode: e.mode })
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('prompt.submit', (_, e) => {
    submits.push(e.text)
    return { text: e.text }
  })
  return { runs, fills, submits, opened, held, files, writes, statuses, piperRuns }
}

const OPTIONS = { projectDir: PROJECT }
const RUN = '/home/me/.local/share/ll-stt/run'
const HF_ON = { on: true, state: 'listening', aec: true, duplex: 'full', wake: 'wake', wake_words: ['claude'], ends_at: 2000000000, utterances: 0, accepted: 0 }

test('/listen on starts hands-free, shows it, and delivers inbox utterances as drafts', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)

  const out = await $.command.run({ command: 'listen', args: 'on' } as any)
  expect(out.text).toMatch(/^Hands-free on \(echo-cancelled/)
  expect(w.runs).toContain('handsfree on --json')
  expect(w.statuses).toContain('mic: hands-free listening')

  w.files[`${RUN}/inbox/1-0001.json`] = JSON.stringify({ text: 'Run the tests.' })
  await clock.advance(700)
  expect(w.fills).toEqual([{ text: 'Run the tests.', mode: 'insert' }])
  expect(w.writes).toContain(`${RUN}/inbox/1-0001.ack`)

  // Delivered once only.
  await clock.advance(700)
  expect(w.fills.length).toBe(1)

  const ui = await $.ui.mount(PANE)
  expect((await ui.find({ type: 'Text', text: /HANDS-FREE ON/ }))?.props.color).toBe('red')
  await ui.unmount()
})

test('a paused hands-free session says why, in the status line and the pane', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen', args: 'on' } as any)
  w.files[`${RUN}/handsfree.json`] = JSON.stringify({ ...HF_ON, state: 'paused', reason: 'screen_locked' })
  await clock.advance(700)
  expect(w.statuses[w.statuses.length - 1]).toBe('mic: hands-free paused (screen locked)')
  const ui = await $.ui.mount(PANE)
  expect((await ui.find({ type: 'Text', text: /PAUSED: screen locked/ }))?.props.color).toBe('yellow')
  await ui.unmount()
})

test('/listen off stops hands-free and clears the indicator', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen', args: 'on' } as any)
  const out = await $.command.run({ command: 'listen', args: 'off' } as any)
  expect(out.text).toBe('Hands-free off.')
  expect(w.statuses[w.statuses.length - 1]).toBeUndefined()
  await clock.advance(700)
  w.files[`${RUN}/inbox/2-0002.json`] = JSON.stringify({ text: 'late' })
  await clock.advance(700)
  expect(w.fills).toEqual([])
})

test('the session ending turns hands-free off', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  mock.clock(on)
  on('session.end', (_, e: any) => ({ sessionId: e.sessionId ?? 's1' }))
  await start($)
  await $.command.run({ command: 'listen', args: 'on' } as any)
  await $.session.end({ reason: 'logout' } as any)
  expect(w.runs).toContain('handsfree off')
})

async function start($: any) {
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
}

test('/listen-panel opens the pane and shows the model', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  mock.clock(on)
  await start($)

  const out = await $.command.run({ command: 'listen-panel' } as any)
  expect(out.text).toBe('Voice Input pane opened.')
  // No mode (or anything else that changes) in the tab title.
  expect(w.opened.every(o => o.title === 'Voice Input')).toBe(true)
  expect(w.piperRuns).toEqual([])

  const ui = await $.ui.mount(PANE)
  expect((await ui.find({ type: 'Text', text: /model base\.en/ }))?.text).toContain('server up')
  await ui.unmount()
})

test('/listen in draft mode puts the transcript in the prompt box, not sent', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)

  const out = await $.command.run({ command: 'listen' } as any)
  expect(out.text).toMatch(/^Listening/)
  await clock.advance(500)

  expect(w.runs).toContain('listen --json')
  expect(w.fills).toEqual([{ text: 'run the tests', mode: 'insert' }])
  expect(w.submits).toEqual([])
})

test('a draft after typed words gets a separating space', { options: OPTIONS }, async ($, on) => {
  const w = world(on, { box: { text: 'please', cursor: 6 } })
  const clock = mock.clock(on)
  await start($)

  await $.command.run({ command: 'listen' } as any)
  await clock.advance(500)
  expect(w.fills).toEqual([{ text: ' run the tests', mode: 'insert' }])
})

test('/listen in send mode submits the transcript', { options: OPTIONS }, async ($, on) => {
  const w = world(on, { status: { ...STATUS, mode: 'send' } })
  const clock = mock.clock(on)
  await start($)

  await $.command.run({ command: 'listen' } as any)
  await clock.advance(500)

  expect(w.submits).toEqual(['run the tests'])
  expect(w.fills).toEqual([])
})

test('/listen again while listening finishes the recording', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  w.held.current = true
  const clock = mock.clock(on)
  await start($)

  await $.command.run({ command: 'listen' } as any)
  await clock.advance(500)
  expect(w.fills).toEqual([])

  const out = await $.command.run({ command: 'listen' } as any)
  expect(out.text).toBe('Finishing the recording…')
  await clock.advance(500)

  expect(w.runs).toContain('stop')
  expect(w.fills).toEqual([{ text: 'run the tests', mode: 'insert' }])
})

test('/listen hold records until stopped', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)

  await $.command.run({ command: 'listen', args: 'hold' } as any)
  await clock.advance(500)
  expect(w.runs).toContain('listen --json --until stop')
})

test('nothing heard leaves the prompt alone and says so', { options: OPTIONS }, async ($, on) => {
  const nothing = { exitCode: 3, stdout: JSON.stringify({ error: { code: 'nothing_heard', message: 'nothing heard' } }), stderr: '' }
  const w = world(on, { listen: nothing })
  const clock = mock.clock(on)
  await start($)

  await $.command.run({ command: 'listen' } as any)
  await clock.advance(500)
  expect(w.fills).toEqual([])

  const ui = await $.ui.mount(PANE)
  expect((await ui.find({ type: 'Text', text: 'nothing heard' }))?.props.dimColor).toBe(true)
  await ui.unmount()
})

test('the mode buttons write the setting through the CLI', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)

  const ui = await $.ui.mount(PANE)
  await ui.press({ key: 'mode:send' })
  await clock.advance(100)
  expect(w.runs).toContain('mode send')
  await ui.unmount()
})

test('a missing projectDir shows the red Set projectDir line', { options: { projectDir: '' } }, async ($, on) => {
  const w = world(on)
  mock.clock(on)
  await start($)

  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  const line = await ui.find({ type: 'Text', text: /Set projectDir/ })
  expect(line?.props.color).toBe('red')
  expect(w.runs).toEqual([])
  await ui.unmount()
})


test('with the Piper plugin installed, /listen-panel still opens its own pane and leaves Piper\'s alone', { options: OPTIONS }, async ($, on) => {
  const w = world(on, { piper: true })
  const clock = mock.clock(on)
  await start($)
  const out = await $.command.run({ command: 'listen-panel' } as any)
  expect(out.text).toBe('Voice Input pane opened.')
  await clock.advance(400)
  expect(w.piperRuns).toEqual([])
  expect(w.opened.filter(o => o.id === 'voice-input').length).toBeGreaterThan(0)
  expect(w.opened.filter(o => o.id === 'voice')).toEqual([])
})

test('without the Piper plugin, the standalone pane carries everything', { options: OPTIONS }, async ($, on) => {
  world(on, { piper: false })
  mock.clock(on)
  await start($)
  const out = await $.command.run({ command: 'listen-panel' } as any)
  expect(out.text).toBe('Voice Input pane opened.')
  const ui = await $.ui.mount(PANE)
  const texts = (await ui.findAll({ type: 'Text' })).map((x: any) => x.text)
  expect(texts.includes('Voice input')).toBe(false) // no section heading when it is the whole pane
  expect(texts.some((x: string) => /control words/.test(x))).toBe(true)
  await ui.unmount()
})


test('the pane shows the wake words with the primary marked, the hint and the gate', { options: OPTIONS }, async ($, on) => {
  world(on)
  mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  expect((await ui.find({ type: 'Text', text: /nybble \(primary\) · nibble · claude/ }))).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /The assistant's name is Nybble\./ }))?.text).toContain('gate wake word')
  expect((await ui.find({ type: 'Input', key: 'wake:words' }))?.props.value).toBe('nybble, nibble, claude')
  expect((await ui.find({ type: 'Button', key: 'wake:save' }))?.props.hotkey).toBe('w')
  expect((await ui.find({ type: 'Button', key: 'wake:test' }))?.props.hotkey).toBe('t')
  await ui.unmount()
})

test('the hotkeys are single characters and none is used twice', { options: OPTIONS }, async ($, on) => {
  world(on)
  mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  const keys = (await ui.findAll({ type: 'Button' })).map((b: any) => b.props.hotkey).filter(Boolean) as string[]
  expect(keys.every(k => /^[0-9a-z]$/.test(k))).toBe(true)
  expect(new Set(keys).size).toBe(keys.length)
  expect(keys).toEqual(expect.arrayContaining(['f', 'l', 'h', 'k', 'w', 't']))
  await ui.unmount()
})

test('Test runs the gate check with the primary word and shows the verdict, no audio', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  await ui.press({ key: 'wake:test' })
  await clock.advance(100)
  expect(w.runs).toContain('wake-test Nybble, this is a test. --json')
  expect(w.runs.some(r => r.startsWith('listen'))).toBe(false)
  expect((await ui.find({ type: 'Text', text: /accepted, delivers "This is a test\."/ }))).toBeDefined()
  await ui.unmount()
})

test('Save sends the field to the CLI and reports what happened to hands-free', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  await ui.press({ key: 'wake:save' })
  await clock.advance(100)
  expect(w.runs).toContain('wake-words nybble, nibble, claude --json')
  expect((await ui.find({ type: 'Text', text: /Wake words saved: nybble, nibble, claude \(hands-free restarted/ }))).toBeDefined()
  await ui.unmount()
})

test('a bad wake word shows the CLI error in red', { options: OPTIONS }, async ($, on) => {
  const w = world(on, { status: { ...STATUS, wake_words: ['a'] } })
  const clock = mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  await ui.press({ key: 'wake:save' })
  await clock.advance(100)
  expect(w.runs).toContain('wake-words a --json')
  expect((await ui.find({ type: 'Text', text: /invalid wake word/ }))?.props.color).toBe('red')
  await ui.unmount()
})

test('typing in the field then pressing Save sends the typed words', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const clock = mock.clock(on)
  await start($)
  await $.command.run({ command: 'listen-panel' } as any)
  const ui = await $.ui.mount(PANE)
  await (ui as any).input({ key: 'wake:words', text: 'Robo, bot' })
  await ui.press({ key: 'wake:save' })
  await clock.advance(100)
  expect(w.runs).toContain('wake-words Robo, bot --json')
  await ui.unmount()
})
