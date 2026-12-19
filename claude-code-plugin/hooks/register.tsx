import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { HandsFreeState, ListenResult, SttStatus } from '../types'

// Voice input over bin/ll-stt of the claude-code-whisper-stt checkout. /listen records from the microphone until
// a pause, transcribes on this machine with whisper.cpp and puts the text in the prompt box as a draft (mode
// "draft", the default) or sends it (mode "send"). /listen while listening finishes the recording at once.
// /listen on|off is hands-free: continuous listening, echo-cancelled so Piper's speech is not heard, barge-in over
// Piper, and a wake word ("Claude, ...") gating what becomes a prompt. Utterances arrive through a private inbox
// the CLI writes (<data_dir>/run/inbox/*.json) and this plugin acknowledges (*.ack) once delivered.
// /listen-panel opens the Voice Input pane: status, model, mic test, mode, hands-free, TTS policy, models.
const PANE = 'voice-input'
const REFRESH_MS = 15000
const SLOW = 600000

const status = atom({ plugin: 'whisper-voice-input', key: 'status' } as const, null, { shape: 'status-1' })
const error = atom({ plugin: 'whisper-voice-input', key: 'error' } as const, '', { shape: 'error-1' })
const phase = atom({ plugin: 'whisper-voice-input', key: 'phase' } as const, '', { shape: 'phase-1' })
const note = atom({ plugin: 'whisper-voice-input', key: 'note' } as const, '', { shape: 'note-1' })
const last = atom({ plugin: 'whisper-voice-input', key: 'last' } as const, '', { shape: 'last-1' })
const hands = atom({ plugin: 'whisper-voice-input', key: 'hands' } as const, null, { shape: 'hands-1' })
// The wake-words field (undefined until edited, then the person's text) and the last gate test's one-line result.
const inputs = atom({ plugin: 'whisper-voice-input', key: 'inputs' } as const, {}, { shape: 'inputs-1' })
const wakeTested = atom({ plugin: 'whisper-voice-input', key: 'wakeTested' } as const, '', { shape: 'wake-tested-1' })

type Options = { projectDir?: string }
let opts: Options = {}
let env: Record<string, string> | null = null
// A recording outlives the /listen dispatch (or button press) that asked for it, so the request is queued here and
// started from the session's own clock, set up in session.start. '' is a default listen, 'stop' one held open.
let pending: string | null = null
const PUMP_MS = 200

const SET_PROJECT_DIR = 'Set projectDir to your claude-code-whisper-stt folder in /config (plugin whisper-voice-input)'
const QUIET = new Set(['nothing_heard', 'cancelled'])
const REASONS: Record<string, string> = {
  screen_locked: 'screen locked', pause_file: 'orchestration paused', max_session: 'session time limit reached',
  stopped: 'turned off', exited: 'stopped unexpectedly',
}
let handsOn = false
let delivering = false

async function projectDir($: any) {
  const dir = (opts.projectDir ?? '').trim()
  if (dir === '~' || dir.startsWith('~/')) return `${(await $.env.get('HOME')) ?? '~'}${dir.slice(1)}`
  return dir || `${$.plugin.root}/..`
}

async function script($: any) {
  return `${await projectDir($)}/bin/ll-stt`
}

// An installed plugin runs from the plugin cache, where the parent folder is not the checkout.
async function needsProjectDir($: any) {
  if ((opts.projectDir ?? '').trim()) return false
  try {
    const r = await $.process.run(['test', '-f', await script($)], { timeoutMs: 5000 })
    return r.exitCode !== 0
  } catch {
    return true
  }
}

async function run($: any, args: string[], timeoutMs = 15000) {
  if (!env) env = { ...(await $.process.hookEnv()) }
  return $.process.run(['bash', await script($), ...args], { env, timeoutMs })
}

function firstLine(r: { stdout?: string; stderr?: string }, fallback: string) {
  return ((r.stderr || r.stdout || fallback).trim().split('\n').slice(-2).join(' ')).slice(0, 200)
}

function parse<T>(text: string): T | null {
  try {
    return JSON.parse(text) as T
  } catch {
    return null
  }
}

async function refresh($: any) {
  try {
    if (await needsProjectDir($)) {
      await update($, error, () => SET_PROJECT_DIR)
      return
    }
    const r = await run($, ['status', '--json'])
    const s = r.exitCode === 0 ? parse<SttStatus>(r.stdout) : null
    if (!s) {
      await update($, error, () => firstLine(r, 'status failed'))
      return
    }
    await update($, status, () => s)
    if (s.handsfree?.on && !handsOn) handsOn = true
    if ((await read($, error)) === SET_PROJECT_DIR) await update($, error, () => '')
    const up = (await $.ui.panes()).some((p: any) => p.id === PANE)
    if (up) await $.ui.open({ id: PANE, title: 'Voice Input' })
  } catch (err) {
    await update($, error, () => String(err).slice(0, 200))
  }
}

// Draft: insert at the cursor (italic until the next edit) so the person reviews it. Send: submit as their words.
async function deliver($: any, text: string, mode: string) {
  await update($, last, () => text)
  if (mode === 'send') {
    await $.prompt.submit({ text, asUser: true })
    await update($, note, () => `Sent: ${text.slice(0, 100)}`)
    return
  }
  const box = await $.prompt.read().catch(() => ({ text: '', cursor: 0 }))
  const before = (box.text ?? '').slice(0, box.cursor ?? 0)
  const lead = before !== '' && !/\s$/.test(before) ? ' ' : ''
  const piece = lead + text
  const filled = await $.prompt.fill({ text: piece, mode: 'insert', decorations: [{ start: lead.length, end: piece.length, italic: true }] })
  await update($, note, () => (filled.isFilled ? 'Transcript is in the prompt box: review, then Enter.' : `Could not fill the prompt box; transcript: ${text}`))
}

async function listenJob($: any, until?: string) {
  await update($, phase, () => 'listening')
  await update($, error, () => '')
  $.ui.status('mic: listening… (/listen again to finish)')
  try {
    if (await needsProjectDir($)) {
      await update($, error, () => SET_PROJECT_DIR)
      return
    }
    const s = await read($, status)
    const max = s?.max_seconds ?? 30
    const r = await run($, ['listen', '--json', ...(until ? ['--until', until] : [])], (max + 120) * 1000)
    const out = parse<ListenResult>(r.stdout)
    if (out?.error) {
      if (QUIET.has(out.error.code)) await update($, note, () => out.error!.message)
      else await update($, error, () => out.error!.message)
    } else if (out?.text) {
      await deliver($, out.text, s?.mode ?? 'draft')
    } else {
      await update($, error, () => firstLine(r, 'listen failed'))
    }
  } catch (err) {
    await update($, error, () => String(err).slice(0, 200))
  } finally {
    await update($, phase, () => '')
    $.ui.status(undefined)
    await refresh($)
  }
}

// One CLI action from the pane: show what runs, then its first output line (or the error in red).
async function act($: any, label: string, args: string[], timeoutMs = 15000) {
  await update($, phase, () => label)
  await update($, error, () => '')
  try {
    const r = await run($, args, timeoutMs)
    if (r.exitCode !== 0) await update($, error, () => firstLine(r, `${args[0]} failed`))
    else await update($, note, () => (r.stdout || '').trim().split('\n')[0].slice(0, 160))
  } catch (err) {
    await update($, error, () => String(err).slice(0, 200))
  } finally {
    await update($, phase, () => '')
    await refresh($)
  }
}

// Save the wake words through the CLI (it validates, rewrites the config line in place, and restarts a running
// hands-free session). The note says what happened to the session.
async function saveWakeWords($: any, text: string) {
  if (text.trim() === '') {
    await update($, error, () => 'Type at least one wake word, comma separated (the first is primary).')
    return
  }
  await update($, phase, () => 'saving wake words…')
  await update($, error, () => '')
  try {
    const r = await run($, ['wake-words', text.trim(), '--json'], 60000)
    const out = parse<{ wake_words?: string[]; handsfree?: string; error?: { message: string } }>(r.stdout)
    if (!out || out.error || r.exitCode !== 0) {
      await update($, error, () => out?.error?.message ?? firstLine(r, 'saving the wake words failed'))
    } else {
      const hf: Record<string, string> = {
        restarted: 'hands-free restarted to use them',
        restart_failed: 'hands-free did not restart: turn it on again',
        not_running: 'the next hands-free session uses them',
      }
      await update($, inputs, cur => ({ ...cur, 'wake:words': undefined }))
      await update($, wakeTested, () => '')
      await update($, note, () => `Wake words saved: ${(out.wake_words ?? []).join(', ')} (${hf[out.handsfree ?? ''] ?? 'saved'}).`)
    }
  } catch (err) {
    await update($, error, () => String(err).slice(0, 200))
  } finally {
    await update($, phase, () => '')
    await refresh($)
  }
}

// Offline gate check: no audio, no transcription. Shows whether a sample sentence passes and what is delivered.
async function testWakeWords($: any, sample: string) {
  try {
    const r = await run($, ['wake-test', sample, '--json'])
    const out = parse<{ accepted?: boolean; delivered?: string; reason?: string; mode?: string; error?: { message: string } }>(r.stdout)
    if (!out || out.error) {
      await update($, error, () => out?.error?.message ?? firstLine(r, 'wake test failed'))
      return
    }
    await update($, error, () => '')
    const verdict = out.accepted
      ? (out.delivered ? `accepted, delivers "${out.delivered}"` : `accepted (${out.reason})`)
      : `ignored (${out.reason})`
    await update($, wakeTested, () => `"${sample}" → ${verdict} · gate ${out.mode}`)
  } catch (err) {
    await update($, error, () => String(err).slice(0, 200))
  }
}

async function micTest($: any) {
  await update($, phase, () => 'mic test: speak for three seconds…')
  await update($, error, () => '')
  try {
    const r = await run($, ['mic-test', '--json'], 30000)
    const out = parse<{ verdict?: string; peak_db?: number; noise_db?: number; error?: { message: string } }>(r.stdout)
    if (!out || out.error) await update($, error, () => out?.error?.message ?? firstLine(r, 'mic test failed'))
    else {
      const words: Record<string, string> = { ok: 'speech detected, the microphone works', quiet: 'very quiet: check the input device', no_speech: 'the microphone works but heard no speech' }
      await update($, note, () => `Mic test: ${words[out.verdict ?? ''] ?? out.verdict} (peak ${out.peak_db} dB, floor ${out.noise_db} dB)`)
    }
  } finally {
    await update($, phase, () => '')
  }
}

function runDir(s: SttStatus | null) {
  return s ? `${s.data_dir}/run` : ''
}

function handsLine(h: HandsFreeState | null) {
  if (!h || !h.on) return undefined
  if (h.state === 'paused') return `mic: hands-free paused (${REASONS[h.reason ?? ''] ?? h.reason})`
  return `mic: hands-free ${h.duplex === 'full' ? 'listening' : 'listening (half duplex)'}`
}

// Read the CLI's hands-free state file and deliver what its inbox holds; every PUMP_MS while it is on.
async function pumpHands($: any) {
  if (!handsOn || delivering) return
  delivering = true
  try {
    const s = await read($, status)
    const dir = runDir(s)
    if (!dir) return
    let h: HandsFreeState | null = null
    try {
      h = JSON.parse(await $.fs.read(`${dir}/handsfree.json`)) as HandsFreeState
    } catch {
      h = null
    }
    const before = await read($, hands)
    if (JSON.stringify(before) !== JSON.stringify(h)) {
      await update($, hands, () => h)
      $.ui.status(handsLine(h))
      if (h && !h.on && before?.on) await update($, note, () => `Hands-free off: ${REASONS[h.reason ?? ''] ?? h.reason}`)
    }
    if (!h || !h.on) {
      handsOn = false
      $.ui.status(undefined)
      return
    }
    let entries: { name: string; kind: string }[] = []
    try {
      entries = await $.fs.list(`${dir}/inbox`)
    } catch {
      entries = []
    }
    const names = new Set(entries.map(e => e.name))
    const items = entries.filter(e => e.kind === 'file' && e.name.endsWith('.json') && !names.has(e.name.replace(/\.json$/, '.ack')))
      .map(e => e.name).sort()
    for (const name of items) {
      let text = ''
      try {
        text = String((JSON.parse(await $.fs.read(`${dir}/inbox/${name}`)) as { text?: string }).text ?? '').trim()
      } catch {
        continue
      }
      await $.fs.write(`${dir}/inbox/${name.replace(/\.json$/, '.ack')}`, '')
      if (text) await deliver($, text, s?.mode ?? 'draft')
    }
  } finally {
    delivering = false
  }
}

async function handsFree($: any, on: boolean) {
  await update($, error, () => '')
  if (await needsProjectDir($)) {
    await update($, error, () => SET_PROJECT_DIR)
    return SET_PROJECT_DIR
  }
  const r = await run($, ['handsfree', on ? 'on' : 'off', '--json'], 30000)
  const out = parse<HandsFreeState & { stopped?: boolean; error?: { message: string } }>(r.stdout)
  if (r.exitCode !== 0 || out?.error) {
    const msg = out?.error?.message ?? firstLine(r, 'hands-free failed')
    await update($, error, () => msg)
    return msg
  }
  await refresh($)
  if (on) {
    handsOn = Boolean(out?.on)
    await update($, hands, () => out ?? null)
    $.ui.status(handsLine(out ?? null))
    const s = await read($, status)
    const gate = s?.wake === 'always' ? 'every utterance becomes a prompt' : `start with "${(s?.wake_words?.[0] ?? 'claude').replace(/^./, c => c.toUpperCase())}, …"`
    const duplex = out?.duplex === 'full' ? 'echo-cancelled, you can talk over Claude' : 'half duplex: the mic is muted while Claude speaks'
    return out?.on ? `Hands-free on (${duplex}); ${gate}. /listen off to stop.` : `Hands-free did not start: ${out?.reason ?? 'unknown'}`
  }
  handsOn = false
  $.ui.status(undefined)
  await update($, hands, () => null)
  return out?.stopped ? 'Hands-free off.' : 'Hands-free was not on.'
}

// Start listening, or finish the recording in progress.
async function toggle($: any, until?: string) {
  if ((await read($, phase)) === 'listening') {
    await run($, ['stop'])
    return 'Finishing the recording…'
  }
  pending = until ?? ''
  return until === 'stop' ? 'Listening until /listen again (or the time limit).' : 'Listening… pause to finish, or /listen again.'
}

// The Voice Input pane's contents (this plugin owns its pane; Piper's speech output has its own Voice pane).
async function voiceSection($: any, e: any) {
  const { Box, Text, Button, Input } = $.ui.resolve(e)
  const s = await read($, status)
  const err = await read($, error)
  const busy = await read($, phase)
  const msg = await read($, note)
  const heard = await read($, last)
  const hs = await read($, hands)
  const vals = (await read($, inputs)) as Record<string, string | undefined>
  const tested = await read($, wakeTested)

  if (!s) {
    return (
      <Box flexDirection="column">
        {err === '' && <Text dimColor>Loading voice input status…</Text>}
        {err !== '' && <Text color="red">{err}</Text>}
      </Box>
    )
  }

  const choice = (key: string, label: string, isOn: boolean, args: string[]) => (
    <Button plain key={key} onPress={() => { void act($, 'working…', args) }}>
      <Text bold={isOn} color={isOn ? 'green' : undefined}>[{isOn ? '●' : ' '}] {label}</Text>
    </Button>
  )
  const listening = busy === 'listening'
  const problems = [
    !s.whisper_cli && 'whisper-cli not found (brew install whisper-cpp)',
    s.recorder === 'none' && 'no recorder (brew install ffmpeg)',
    !s.model_installed && `model ${s.model} not installed`,
  ].filter(Boolean) as string[]

  const words = s.wake_words ?? []
  const primary = words[0] ?? 'claude'
  const wakeText = vals['wake:words'] ?? words.join(', ')
  const hfOn = Boolean(hs?.on)
  const until = hs?.ends_at ? new Date(hs.ends_at * 1000).toTimeString().slice(0, 5) : ''
  const indicator = !hfOn
    ? <Text dimColor>○ hands-free off</Text>
    : hs?.state === 'paused'
      ? <Text bold color="yellow">❚❚ HANDS-FREE PAUSED: {REASONS[hs?.reason ?? ''] ?? hs?.reason} (resumes by itself; off at {until})</Text>
      : <Text bold color="red">● HANDS-FREE ON: microphone open · {hs?.duplex === 'full' ? 'echo-cancelled, barge-in on' : 'half duplex (muted while TTS speaks)'} · {hs?.wake === 'always' ? 'every utterance' : `wake word "${hs?.wake_words?.[0] ?? 'claude'}"`} · off at {until} · {hs?.accepted ?? 0}/{hs?.utterances ?? 0} accepted</Text>

  return (
    <Box flexDirection="column">
      {indicator}
      <Text>
        model {s.model} · {s.language} · recorder {s.recorder} · server{' '}
        <Text color={s.server === 'up' ? 'green' : 'yellow'}>{s.server}</Text>
        {s.server_backend ? ` (${s.server_backend})` : ''} · TTS lock {s.tts_lock.held ? `held by ${s.tts_lock.host || '?'}` : 'free'}
      </Text>
      {problems.map(p => <Text color="red">{p}</Text>)}
      {busy !== '' && <Text color="cyan">{listening ? '● listening… pause to finish' : busy}</Text>}
      {err !== '' && <Text color="red">{err}</Text>}
      {err === '' && busy === '' && msg !== '' && <Text dimColor>{msg}</Text>}

      <Box flexDirection="row" gap={2}>
        <Button plain key="handsfree" hotkey="f" onPress={() => { void handsFree($, !hfOn) }}>
          <Text bold color={hfOn ? 'red' : undefined}>{hfOn ? 'Hands-free off' : 'Hands-free on'}</Text>
        </Button>
        {!listening && !hfOn && (
          <Button plain key="listen" hotkey="l" onPress={() => { void toggle($) }}><Text bold>Listen</Text></Button>
        )}
        {!listening && !hfOn && (
          <Button plain key="hold" hotkey="h" onPress={() => { void toggle($, 'stop') }}><Text bold>Listen until stopped</Text></Button>
        )}
        {listening && (
          <Button plain key="finish" hotkey="x" onPress={() => { void run($, ['stop']) }}><Text bold>Stop and transcribe</Text></Button>
        )}
        {listening && (
          <Button plain key="cancel" hotkey="c" onPress={() => { void run($, ['cancel']) }}><Text bold>Cancel</Text></Button>
        )}
        {!listening && (
          <Button plain key="mic" hotkey="k" onPress={() => { void micTest($) }}><Text>Mic test</Text></Button>
        )}
        <Button plain key="stt:refresh" onPress={() => { void refresh($) }}><Text>refresh</Text></Button>
      </Box>

      <Box flexDirection="row" gap={1}>
        <Text dimColor>mode</Text>
        {choice('mode:draft', 'draft (review first)', s.mode === 'draft', ['mode', 'draft'])}
        {choice('mode:send', 'send immediately', s.mode === 'send', ['mode', 'send'])}
      </Box>
      <Box flexDirection="row" gap={1}>
        <Text dimColor>hands-free input</Text>
        {choice('wake:wake', `wake word (${(s.wake_words ?? ['claude']).join(', ')})`, s.wake !== 'always', ['wake', 'wake'])}
        {choice('wake:always', 'every utterance', s.wake === 'always', ['wake', 'always'])}
        <Text dimColor>· echo cancellation {s.capture_helper ? (s.aec === 'off' ? 'off' : 'available') : 'not built (ll-stt build-helper)'}</Text>
      </Box>
      <Box flexDirection="column">
        <Text>
          <Text dimColor>wake words</Text> {words.length === 0 ? '(none: every utterance passes)' : words.map((w, i) => (i === 0 ? `${w} (primary)` : w)).join(' · ')}
        </Text>
        <Text dimColor>
          hint to the transcriber: {s.wake_hint || '(none)'}{s.wake === 'always' ? ' · not used while the gate is "every utterance"' : ''} · gate {s.wake === 'always' ? 'every utterance' : 'wake word'}
        </Text>
        <Box flexDirection="row" gap={1}>
          <Input key="wake:words" label="wake words " placeholder="nybble, nibble, claude" value={wakeText}
            onInput={(v: string) => { void update($, inputs, cur => ({ ...cur, 'wake:words': v })) }}
            submitLabel="save" onSubmit={(v: string) => { void saveWakeWords($, v) }} />
        </Box>
        <Box flexDirection="row" gap={2}>
          <Button plain key="wake:save" hotkey="w" onPress={() => { void saveWakeWords($, wakeText) }}><Text bold>Save wake words</Text></Button>
          <Button plain key="wake:test" hotkey="t" onPress={() => { void testWakeWords($, `${primary.replace(/^./, c => c.toUpperCase())}, this is a test.`) }}><Text bold>Test</Text></Button>
          <Text dimColor>comma list, 1-10 words, first is primary · saving restarts a running hands-free session</Text>
        </Box>
        {tested !== '' && <Text>{tested}</Text>}
      </Box>
      <Box flexDirection="row" gap={1}>
        <Text dimColor>barge-in</Text>
        {(['pause', 'duck', 'stop', 'off'] as const).map(m => choice(`barge:${m}`, m, (s.barge_in ?? 'pause') === m, ['barge', m]))}
      </Box>
      {s.controls && (
        <Text dimColor>
          control words (say only the word): {(s.controls.hush ?? []).slice(0, 4).join('/')} → stop this message · {(s.controls.mute ?? []).join('/')} · {(s.controls.unmute ?? []).join('/')} · {(s.controls.volume_down ?? []).slice(0, 2).join('/')} · {(s.controls.volume_up ?? []).slice(0, 2).join('/')}
        </Text>
      )}
      <Box flexDirection="row" gap={1}>
        <Text dimColor>ends on</Text>
        {choice('until:silence', `pause (${s.silence_seconds}s)`, s.listen_until === 'silence', ['until', 'silence'])}
        {choice('until:stop', 'stop only', s.listen_until === 'stop', ['until', 'stop'])}
        <Text dimColor>· max {s.max_seconds}s</Text>
      </Box>
      <Box flexDirection="row" gap={1}>
        <Text dimColor>TTS while listening</Text>
        {(['stop', 'wait', 'ignore'] as const).map(p => choice(`tts:${p}`, p, s.tts_policy === p, ['tts', p]))}
      </Box>
      <Box flexDirection="row" gap={1}>
        <Text dimColor>server</Text>
        <Button plain key="server" onPress={() => { void act($, s.server === 'up' ? 'stopping server…' : 'starting server…', ['serve', s.server === 'up' ? 'stop' : 'start'], 60000) }}>
          <Text bold>{s.server === 'up' ? 'Stop' : 'Start'}</Text>
        </Button>
        <Text dimColor>{s.endpoint}</Text>
      </Box>
      {heard !== '' && <Text dimColor>last: {heard.slice(0, 200)}</Text>}

      <Text bold>Models</Text>
      {s.models.map(m => (
        <Box flexDirection="row" gap={2}>
          <Text bold={m.active} color={m.active ? 'green' : undefined}>
            {m.active ? '●' : m.installed ? '○' : ' '} {m.name.padEnd(9)} {String(m.mb).padStart(4)} MB {m.english_only ? 'English' : 'multilingual'}
          </Text>
          {!m.active && (
            <Button plain key={`use:${m.name}`} onPress={() => { void act($, `switching to ${m.name}…`, ['models', 'use', m.name], SLOW) }}>
              <Text>{m.installed ? 'Use' : 'Install and use'}</Text>
            </Button>
          )}
        </Box>
      ))}
    </Box>
  )
}

export const register: Register = (on, options) => {
  opts = (options ?? {}) as Options

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await $.command.register({ name: 'listen', description: 'Speak a prompt: record, transcribe locally, review in the prompt box', argumentHint: '[on|off|hold|stop|cancel]', immediate: true })
    await $.command.register({ name: 'listen-panel', description: 'Open the Voice Input pane: status, model, mic test, mode' })
    await refresh($)
    // Hands-free already on (started earlier, or from a terminal): show it and deliver its utterances here too.
    const s0 = await read($, status)
    if (s0?.handsfree?.on) {
      handsOn = true
      $.ui.status(handsLine(s0.handsfree))
    }
    $.clock.every(REFRESH_MS, () => refresh($))
    $.clock.every(PUMP_MS, () => {
      if (pending === null) return
      const until = pending
      pending = null
      void listenJob($, until || undefined)
    })
    $.clock.every(300, () => pumpHands($))
    return started
  })

  on('command.run', { command: 'listen' }, async ($, e) => {
    const arg = String((e as any).args ?? '').trim()
    if (arg === 'cancel') {
      await run($, ['cancel'])
      return { text: 'Listening cancelled.' }
    }
    if (arg === 'stop') {
      await run($, ['stop'])
      return { text: 'Finishing the recording…' }
    }
    if (arg === 'on' || arg === 'off') return { text: await handsFree($, arg === 'on') }
    if (handsOn) return { text: 'Hands-free is on: just speak (/listen off to stop).' }
    return { text: await toggle($, arg === 'hold' ? 'stop' : undefined) }
  })

  // Privacy: the microphone does not outlive the session that turned it on (a /clear keeps it).
  on('session.end', async ($, e, next) => {
    if (handsOn && (e as any).reason !== 'clear') {
      try {
        await run($, ['handsfree', 'off'], 10000)
      } catch {
        // the CLI's maximum session length still ends it
      }
      handsOn = false
    }
    return next(e)
  })

  on('command.run', { command: 'listen-panel' }, async $ => {
    await refresh($)
    // Each plugin owns its own pane (owner, 2026-12-18): speech input here, Piper's speech output in its Voice pane.
    await $.ui.open({ id: PANE, title: 'Voice Input' })
    return { text: 'Voice Input pane opened.' }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => voiceSection($, e))
}
