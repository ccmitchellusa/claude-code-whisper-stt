export type ModelInfo = {
  name: string
  mb: number
  english_only: boolean
  license: string
  description: string
  installed: boolean
  active: boolean
}

export type SttStatus = {
  model: string
  model_installed: boolean
  language: string
  mode: 'draft' | 'send'
  listen_until: 'silence' | 'stop'
  max_seconds: number
  silence_seconds: number
  recorder: string
  input_device: string
  whisper_cli: string | null
  whisper_server: string | null
  server: 'up' | 'down'
  server_backend: string | null
  endpoint: string
  listening: boolean
  tts_policy: 'stop' | 'wait' | 'ignore'
  tts_lock: { held: boolean; host: string }
  config: string
  data_dir: string
  handsfree?: HandsFreeState
  capture_helper?: string | null
  aec?: 'auto' | 'on' | 'off'
  wake?: 'wake' | 'always'
  wake_words?: string[]
  wake_hint?: string
  barge_in?: 'pause' | 'duck' | 'stop' | 'off'
  controls?: { hush?: string[]; mute?: string[]; unmute?: string[]; volume_down?: string[]; volume_up?: string[] } | null
  models: ModelInfo[]
}

export type HandsFreeState = {
  on: boolean
  state: 'listening' | 'paused' | 'off'
  reason?: string
  aec?: boolean
  duplex?: 'full' | 'half'
  capture?: string
  pid?: number
  started?: number
  ends_at?: number
  wake?: 'wake' | 'always'
  wake_words?: string[]
  utterances?: number
  accepted?: number
  ignored?: number
  barge_ins?: number
}

export type ListenResult = {
  text?: string
  model?: string
  audio_seconds?: number
  transcribe_ms?: number
  backend?: string
  error?: { code: string; message: string }
}

declare module 'claude-code' {
  interface PluginState {
    'whisper-voice-input': {
      status: Shaped<SttStatus | null>
      error: Shaped<string>
      phase: Shaped<string>
      note: Shaped<string>
      last: Shaped<string>
      hands: Shaped<HandsFreeState | null>
      inputs: Shaped<Record<string, string | undefined>>
      wakeTested: Shaped<string>
    }
  }
}
