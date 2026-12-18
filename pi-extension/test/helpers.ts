// Test doubles: a mocked Pi extension API and context, and a recording process runner.
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { Exec, HandsFreeState, ListenResult, MicTestResult, ModelInfo, RunOptions, RunResult, SttStatus } from "../src/cli.ts";

export const MODELS: ModelInfo[] = [
	{ name: "tiny.en", mb: 78, english_only: true, license: "MIT", description: "tiny", installed: true, active: false },
	{ name: "base.en", mb: 148, english_only: true, license: "MIT", description: "base", installed: true, active: true },
	{ name: "small.en", mb: 488, english_only: true, license: "MIT", description: "small", installed: false, active: false },
];

export function makeStatus(over: Partial<SttStatus> = {}): SttStatus {
	return {
		model: "base.en",
		model_installed: true,
		language: "en",
		mode: "draft",
		listen_until: "silence",
		max_seconds: 30,
		silence_seconds: 1.5,
		recorder: "ffmpeg",
		input_device: "default",
		whisper_cli: "/opt/homebrew/bin/whisper-cli",
		whisper_server: "/opt/homebrew/bin/whisper-server",
		server: "up",
		server_backend: "whisper-server",
		endpoint: "http://127.0.0.1:5112/v1/audio/transcriptions",
		listening: false,
		tts_policy: "stop",
		tts_lock: { held: false, host: "" },
		config: "/home/me/.config/ll-stt/config.sh",
		data_dir: "/home/me/.local/share/ll-stt",
		barge_in: "pause",
		wake: "wake",
		wake_words: ["claude"],
		controls: {
			hush: ["hush", "shh", "shush", "quiet"],
			mute: ["mute"],
			unmute: ["unmute"],
			volume_down: ["volume down", "quieter"],
			volume_up: ["volume up", "louder"],
		},
		models: MODELS.map((m) => ({ ...m })),
		...over,
	} as SttStatus;
}

export interface Call {
	cmd: string;
	args: string[];
	opts?: RunOptions & { input?: string };
}

export class FakeExec implements Exec {
	status: SttStatus = makeStatus();
	runs: Call[] = [];
	detached: Call[] = [];
	listenResult: ListenResult = { text: "run the tests", model: "base.en" };
	micTestResult: MicTestResult = { verdict: "ok", peak_db: -12.4, noise_db: -45.2, speech: true, recorder: "ffmpeg", seconds: 3 };
	files: Record<string, string> = {};
	writes: string[] = [];
	fail: ((c: Call) => RunResult | undefined) | undefined;
	held = { current: false };
	private releaseListen: (() => void) | null = null;

	cliCalls(): string[][] {
		return this.runs.filter((c) => c.cmd === "bash" && c.args[0]?.endsWith("ll-stt")).map((c) => c.args.slice(1));
	}

	async run(cmd: string, args: string[], opts?: RunOptions): Promise<RunResult> {
		const call = { cmd, args, opts };
		this.runs.push(call);
		const forced = this.fail?.(call);
		if (forced) return forced;

		const ok = (stdout = ""): RunResult => ({ code: 0, stdout, stderr: "" });
		if (cmd !== "bash") return ok();

		const [_script, ...rest] = args;
		const sub = rest[0];

		if (sub === "status") {
			return ok(JSON.stringify(this.status));
		}
		if (sub === "listen") {
			if (this.held.current) {
				await new Promise<void>((resolve) => {
					this.releaseListen = resolve;
				});
			}
			return ok(JSON.stringify(this.listenResult));
		}
		if (sub === "stop") {
			if (this.releaseListen) {
				this.releaseListen();
				this.releaseListen = null;
			}
			return ok("Stopped.");
		}
		if (sub === "cancel") {
			if (this.releaseListen) {
				this.releaseListen();
				this.releaseListen = null;
			}
			return ok("Cancelled.");
		}
		if (sub === "handsfree") {
			const action = rest[1];
			if (action === "on") {
				const hs: HandsFreeState = {
					on: true,
					state: "listening",
					aec: true,
					duplex: "full",
					wake: "wake",
					wake_words: ["claude"],
					ends_at: Math.floor(Date.now() / 1000) + 1800,
					utterances: 0,
					accepted: 0,
				};
				this.status = { ...this.status, handsfree: hs };
				this.files[`${this.status.data_dir}/run/handsfree.json`] = JSON.stringify(hs);
				return ok(JSON.stringify(hs));
			}
			if (action === "off") {
				const hs: HandsFreeState = {
					on: false,
					state: "off",
					reason: "stopped",
				};
				this.status = { ...this.status, handsfree: hs };
				this.files[`${this.status.data_dir}/run/handsfree.json`] = JSON.stringify(hs);
				return ok(JSON.stringify({ stopped: true }));
			}
			return ok(JSON.stringify(this.status.handsfree ?? { on: false, state: "off" }));
		}
		if (sub === "mic-test") {
			return ok(JSON.stringify(this.micTestResult));
		}
		if (sub === "mode") {
			this.status = { ...this.status, mode: rest[1] as "draft" | "send" };
			return ok(`mode: ${rest[1]}`);
		}
		if (sub === "wake") {
			this.status = { ...this.status, wake: rest[1] as "wake" | "always" };
			return ok(`wake: ${rest[1]}`);
		}
		if (sub === "barge") {
			this.status = { ...this.status, barge_in: rest[1] as "pause" | "duck" | "stop" | "off" };
			return ok(`barge: ${rest[1]}`);
		}
		if (sub === "until") {
			this.status = { ...this.status, listen_until: rest[1] as "silence" | "stop" };
			return ok(`until: ${rest[1]}`);
		}
		if (sub === "tts") {
			this.status = { ...this.status, tts_policy: rest[1] as "stop" | "wait" | "ignore" };
			return ok(`tts: ${rest[1]}`);
		}
		if (sub === "serve") {
			const act = rest[1];
			if (act === "start") {
				this.status = { ...this.status, server: "up" };
				return ok(`Serving ${this.status.model} on ${this.status.endpoint}`);
			}
			if (act === "stop") {
				this.status = { ...this.status, server: "down" };
				return ok("Stopped.");
			}
		}
		if (sub === "models") {
			const act = rest[1];
			const name = rest[2];
			if (act === "use" && name) {
				const models = this.status.models.map((m) => ({
					...m,
					active: m.name === name,
					installed: m.name === name ? true : m.installed,
				}));
				this.status = { ...this.status, model: name, model_installed: true, models };
				return ok(`Using ${name}.`);
			}
		}

		return ok(`ran ${rest.join(" ")}`);
	}

	spawnDetached(cmd: string, args: string[], opts?: { input?: string; env?: Record<string, string> }): void {
		this.detached.push({ cmd, args, opts });
	}
}

export const fakeTheme = {
	fg: (_c: string, t: string) => t,
	bold: (t: string) => t,
};

type Handler = (event: any, ctx: any) => any;

export function mockPi() {
	const handlers = new Map<string, Handler[]>();
	const commands = new Map<string, { description?: string; handler: (args: string, ctx: any) => any; getArgumentCompletions?: (p: string) => any }>();
	const shortcuts = new Map<string, { description?: string; handler: (ctx: any) => any }>();
	const userMessages: string[] = [];

	const pi = {
		on: (event: string, handler: Handler) => {
			handlers.set(event, [...(handlers.get(event) ?? []), handler]);
		},
		registerCommand: (name: string, options: any) => {
			commands.set(name, options);
		},
		registerShortcut: (shortcut: string, options: any) => {
			shortcuts.set(shortcut, options);
		},
		sendUserMessage: (msg: string) => {
			userMessages.push(msg);
		},
	} as unknown as ExtensionAPI;

	return {
		pi,
		commands,
		shortcuts,
		userMessages,
		events: () => [...handlers.keys()],
		async emit(event: string, payload: Record<string, unknown>, ctx: any) {
			let result: unknown;
			for (const h of handlers.get(event) ?? []) {
				result = (await h({ type: event, ...payload }, ctx)) ?? result;
			}
			return result;
		},
	};
}

export interface Overlay {
	component: any;
	options: any;
	closed: Promise<unknown>;
}

export function mockCtx(over: { mode?: string; hasUI?: boolean; initialText?: string } = {}) {
	const notes: { message: string; type?: string }[] = [];
	const statuses = new Map<string, string | undefined>();
	const widgets = new Map<string, string[] | undefined>();
	const overlays: Overlay[] = [];
	const renders = { count: 0 };
	let editorText = over.initialText ?? "";

	const ctx = {
		mode: over.mode ?? "tui",
		hasUI: over.hasUI ?? true,
		cwd: "/work",
		signal: undefined as AbortSignal | undefined,
		ui: {
			theme: fakeTheme,
			notify: (message: string, type?: string) => notes.push({ message, type }),
			setStatus: (key: string, text: string | undefined) => statuses.set(key, text),
			setWidget: (key: string, lines: string[] | undefined) => widgets.set(key, lines),
			getEditorText: () => editorText,
			setEditorText: (text: string) => {
				editorText = text;
			},
			custom: (factory: any, options: any) => {
				let close!: (v: unknown) => void;
				const closed = new Promise<unknown>((r) => (close = r));
				const tui = { requestRender: () => renders.count++, terminal: { rows: 40, columns: 100 } };
				const component = factory(tui, fakeTheme, { matches: () => false }, (v: unknown) => close(v));
				overlays.push({ component, options, closed });
				return closed;
			},
		},
	};

	return { ctx, notes, statuses, widgets, overlays, renders, getEditorText: () => editorText };
}

export const tick = () => new Promise<void>((r) => setImmediate(r));
