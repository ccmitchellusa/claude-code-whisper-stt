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
  models: ModelInfo[]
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
    }
  }
}
