// The Voice Input overlay. Pi has no docked side pane, so the Voice Input pane is a keyboard-driven
// overlay opened by /listen-panel or /listen panel. All actions run through the CLI (see cli.ts); the panel
// renders state, models, and audio tests, and maps keys to CLI operations.
import { type KeyId, matchesKey, truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import type { HandsFreeState, ModelInfo, SttStatus } from "./cli.ts";
import { formatReason, statusWidget } from "./text.ts";

export type Tab = "settings" | "models";

const TABS: { id: Tab; label: string }[] = [
	{ id: "settings", label: "Settings & Actions" },
	{ id: "models", label: "Models" },
];

const MODES = ["draft", "send"] as const;
const WAKES = ["wake", "always"] as const;
const BARGES = ["pause", "duck", "stop", "off"] as const;
const UNTILS = ["silence", "stop"] as const;
const TTS_POLICIES = ["stop", "wait", "ignore"] as const;

export interface PanelApi {
	status(): Promise<SttStatus>;
	act(args: string[], timeoutMs?: number): Promise<string>;
	handsfree(action: "on" | "off" | "status"): Promise<HandsFreeState & { stopped?: boolean; error?: { message: string } }>;
	micTest(seconds?: number): Promise<{ verdict?: string; peak_db?: number; noise_db?: number; error?: { message: string } }>;
	stop(): Promise<void>;
	cancel(): Promise<void>;
}

export interface ThemeLike {
	fg(color: "accent" | "success" | "warning" | "error" | "dim" | "muted", text: string): string;
	bold(text: string): string;
}

export interface PanelDeps {
	api: PanelApi;
	theme: ThemeLike;
	requestRender: () => void;
	done: () => void;
	rows?: () => number;
	tab?: Tab;
	initial?: SttStatus;
	onStatus?: (s: SttStatus) => void;
	onListen?: (until?: string) => Promise<void>;
}

interface SettingRow {
	id: string;
	label: string;
	getDisplay: (s: SttStatus) => string;
	action?: (panel: VoicePanel, s: SttStatus) => Promise<void>;
	next?: (panel: VoicePanel, s: SttStatus) => Promise<void>;
	prev?: (panel: VoicePanel, s: SttStatus) => Promise<void>;
}

const isChar = (data: string, c: string) => matchesKey(data, c as KeyId) || matchesKey(data, `shift+${c}` as KeyId);

export class VoicePanel {
	private status: SttStatus | undefined;
	private tab: Tab;
	private cursor: Record<Tab, number> = { settings: 0, models: 0 };
	private busy = "";
	private error = "";
	private note = "";
	private pending: Promise<unknown> = Promise.resolve();
	private _focused = false;

	private readonly d: PanelDeps;

	private readonly settingsRows: SettingRow[] = [
		{
			id: "handsfree",
			label: "Hands-free",
			getDisplay: (s) => (s.handsfree?.on ? (s.handsfree.state === "paused" ? "PAUSED" : "ON") : "OFF"),
			action: async () => this.toggleHandsfree(),
		},
		{
			id: "listen",
			label: "Listen",
			getDisplay: (s) => (s.listening ? "LISTENING" : "idle"),
			action: async () => this.triggerListen(),
		},
		{
			id: "hold",
			label: "Listen hold",
			getDisplay: () => "record until stopped",
			action: async () => this.triggerListen("stop"),
		},
		{
			id: "mictest",
			label: "Mic test",
			getDisplay: () => "record 3s level test",
			action: async () => this.runMicTest(),
		},
		{
			id: "mode",
			label: "Mode",
			getDisplay: (s) => (s.mode === "draft" ? "draft (review first)" : "send (immediately)"),
			action: async (_p, s) => this.setMode(s.mode === "draft" ? "send" : "draft"),
			next: async (_p, s) => this.setMode(s.mode === "draft" ? "send" : "draft"),
			prev: async (_p, s) => this.setMode(s.mode === "draft" ? "send" : "draft"),
		},
		{
			id: "wake",
			label: "Hands-free wake",
			getDisplay: (s) => (s.wake === "always" ? "every utterance" : `wake word (${(s.wake_words ?? ["claude"]).join(", ")})`),
			action: async (_p, s) => this.setWake(s.wake === "always" ? "wake" : "always"),
			next: async (_p, s) => this.setWake(s.wake === "always" ? "wake" : "always"),
			prev: async (_p, s) => this.setWake(s.wake === "always" ? "wake" : "always"),
		},
		{
			id: "barge",
			label: "Barge-in",
			getDisplay: (s) => s.barge_in ?? "pause",
			action: async (_p, s) => this.cycleBarge(s.barge_in ?? "pause", 1),
			next: async (_p, s) => this.cycleBarge(s.barge_in ?? "pause", 1),
			prev: async (_p, s) => this.cycleBarge(s.barge_in ?? "pause", -1),
		},
		{
			id: "until",
			label: "Ends on",
			getDisplay: (s) => (s.listen_until === "silence" ? `pause (${s.silence_seconds}s)` : "stop only"),
			action: async (_p, s) => this.setUntil(s.listen_until === "silence" ? "stop" : "silence"),
			next: async (_p, s) => this.setUntil(s.listen_until === "silence" ? "stop" : "silence"),
			prev: async (_p, s) => this.setUntil(s.listen_until === "silence" ? "stop" : "silence"),
		},
		{
			id: "tts",
			label: "TTS policy",
			getDisplay: (s) => s.tts_policy ?? "stop",
			action: async (_p, s) => this.cycleTts(s.tts_policy ?? "stop", 1),
			next: async (_p, s) => this.cycleTts(s.tts_policy ?? "stop", 1),
			prev: async (_p, s) => this.cycleTts(s.tts_policy ?? "stop", -1),
		},
		{
			id: "server",
			label: "Server",
			getDisplay: (s) => `${s.server === "up" ? "Running" : "Stopped"} (${s.endpoint})`,
			action: async (_p, s) => this.toggleServer(s.server === "up"),
		},
	];

	constructor(deps: PanelDeps) {
		this.d = deps;
		this.tab = deps.tab ?? "settings";
		this.status = deps.initial;
		this.queue(() => this.reload());
	}

	get focused(): boolean {
		return this._focused;
	}
	set focused(v: boolean) {
		this._focused = v;
	}

	idle(): Promise<void> {
		return this.pending.then(
			() => undefined,
			() => undefined,
		);
	}

	invalidate(): void {}

	private queue<T>(fn: () => Promise<T>): Promise<T> {
		const next = this.pending.then(fn, fn);
		this.pending = next.then(
			() => undefined,
			() => undefined,
		);
		return next;
	}

	async reload(): Promise<void> {
		try {
			const s = await this.d.api.status();
			this.status = s;
			this.error = "";
			this.d.onStatus?.(s);
		} catch (e) {
			this.error = (e as Error).message;
		}
		this.d.requestRender();
	}

	private async executeAct(label: string, args: string[], timeoutMs = 15000): Promise<void> {
		this.busy = label;
		this.error = "";
		this.d.requestRender();
		try {
			const out = await this.d.api.act(args, timeoutMs);
			this.note = out.split("\n")[0]?.slice(0, 120) ?? "";
			await this.reload();
		} catch (e) {
			this.error = (e as Error).message;
		} finally {
			this.busy = "";
			this.d.requestRender();
		}
	}

	async toggleHandsfree(): Promise<void> {
		const currentOn = Boolean(this.status?.handsfree?.on);
		this.busy = currentOn ? "stopping hands-free…" : "starting hands-free…";
		this.error = "";
		this.d.requestRender();
		try {
			const res = await this.d.api.handsfree(currentOn ? "off" : "on");
			if (res.error) {
				this.error = res.error.message;
			} else {
				this.note = currentOn ? "Hands-free turned off." : "Hands-free turned on.";
			}
			await this.reload();
		} catch (e) {
			this.error = (e as Error).message;
		} finally {
			this.busy = "";
			this.d.requestRender();
		}
	}

	async triggerListen(until?: string): Promise<void> {
		if (this.d.onListen) {
			await this.d.onListen(until);
			await this.reload();
			return;
		}
		if (this.status?.listening) {
			await this.d.api.stop();
			this.note = "Finishing recording…";
		} else {
			this.note = until === "stop" ? "Listening until stopped…" : "Listening…";
		}
		await this.reload();
	}

	async runMicTest(): Promise<void> {
		this.busy = "mic test: speak for three seconds…";
		this.error = "";
		this.d.requestRender();
		try {
			const res = await this.d.api.micTest(3);
			if (res.error) {
				this.error = res.error.message;
			} else {
				const words: Record<string, string> = {
					ok: "speech detected, microphone works",
					quiet: "very quiet: check input device",
					no_speech: "microphone works but heard no speech",
				};
				this.note = `Mic test: ${words[res.verdict ?? ""] ?? res.verdict} (peak ${res.peak_db} dB, floor ${res.noise_db} dB)`;
			}
		} catch (e) {
			this.error = (e as Error).message;
		} finally {
			this.busy = "";
			this.d.requestRender();
		}
	}

	async setMode(mode: "draft" | "send"): Promise<void> {
		await this.executeAct(`setting mode to ${mode}…`, ["mode", mode]);
	}

	async setWake(wake: "wake" | "always"): Promise<void> {
		await this.executeAct(`setting wake mode to ${wake}…`, ["wake", wake]);
	}

	async cycleBarge(current: string, step: number): Promise<void> {
		const idx = BARGES.indexOf(current as (typeof BARGES)[number]);
		const next = BARGES[(idx + step + BARGES.length) % BARGES.length];
		await this.executeAct(`setting barge-in to ${next}…`, ["barge", next]);
	}

	async setUntil(until: "silence" | "stop"): Promise<void> {
		await this.executeAct(`setting ends-on to ${until}…`, ["until", until]);
	}

	async cycleTts(current: string, step: number): Promise<void> {
		const idx = TTS_POLICIES.indexOf(current as (typeof TTS_POLICIES)[number]);
		const next = TTS_POLICIES[(idx + step + TTS_POLICIES.length) % TTS_POLICIES.length];
		await this.executeAct(`setting TTS policy to ${next}…`, ["tts", next]);
	}

	async toggleServer(isUp: boolean): Promise<void> {
		await this.executeAct(isUp ? "stopping server…" : "starting server…", ["serve", isUp ? "stop" : "start"], 60000);
	}

	async useModel(modelName: string): Promise<void> {
		await this.executeAct(`switching to model ${modelName}…`, ["models", "use", modelName], 180000);
	}

	handleInput(data: string): void {
		if (matchesKey(data, "escape") || isChar(data, "q")) {
			this.d.done();
			return;
		}

		if (isChar(data, "1")) {
			this.tab = "settings";
			this.d.requestRender();
			return;
		}
		if (isChar(data, "2")) {
			this.tab = "models";
			this.d.requestRender();
			return;
		}
		if (matchesKey(data, "tab")) {
			this.tab = this.tab === "settings" ? "models" : "settings";
			this.d.requestRender();
			return;
		}
		if (matchesKey(data, "shift+tab")) {
			this.tab = this.tab === "settings" ? "models" : "settings";
			this.d.requestRender();
			return;
		}

		// Direct action hotkeys
		if (isChar(data, "f")) {
			void this.queue(() => this.toggleHandsfree());
			return;
		}
		if (isChar(data, "l")) {
			void this.queue(() => this.triggerListen());
			return;
		}
		if (isChar(data, "h")) {
			void this.queue(() => this.triggerListen("stop"));
			return;
		}
		if (isChar(data, "x")) {
			void this.queue(async () => {
				await this.d.api.stop();
				this.note = "Stopped recording.";
				await this.reload();
			});
			return;
		}
		if (isChar(data, "c")) {
			void this.queue(async () => {
				await this.d.api.cancel();
				this.note = "Cancelled recording.";
				await this.reload();
			});
			return;
		}
		if (isChar(data, "k")) {
			void this.queue(() => this.runMicTest());
			return;
		}
		if (isChar(data, "r")) {
			void this.queue(() => this.reload());
			return;
		}

		const s = this.status;
		if (!s) return;

		if (this.tab === "settings") {
			const max = this.settingsRows.length - 1;
			if (matchesKey(data, "up")) {
				this.cursor.settings = Math.max(0, this.cursor.settings - 1);
				this.d.requestRender();
				return;
			}
			if (matchesKey(data, "down")) {
				this.cursor.settings = Math.min(max, this.cursor.settings + 1);
				this.d.requestRender();
				return;
			}
			const row = this.settingsRows[this.cursor.settings];
			if (matchesKey(data, "return") || matchesKey(data, "space")) {
				if (row?.action) void this.queue(() => row.action!(this, s));
				return;
			}
			if (matchesKey(data, "right")) {
				if (row?.next) void this.queue(() => row.next!(this, s));
				return;
			}
			if (matchesKey(data, "left")) {
				if (row?.prev) void this.queue(() => row.prev!(this, s));
				return;
			}
		} else if (this.tab === "models") {
			const models = s.models ?? [];
			const max = Math.max(0, models.length - 1);
			if (matchesKey(data, "up")) {
				this.cursor.models = Math.max(0, this.cursor.models - 1);
				this.d.requestRender();
				return;
			}
			if (matchesKey(data, "down")) {
				this.cursor.models = Math.min(max, this.cursor.models + 1);
				this.d.requestRender();
				return;
			}
			if (matchesKey(data, "return") || matchesKey(data, "space")) {
				const m = models[this.cursor.models];
				if (m && !m.active) {
					void this.queue(() => this.useModel(m.name));
				}
				return;
			}
		}
	}

	render(width: number): string[] {
		const theme = this.d.theme;
		const lines: string[] = [];
		const s = this.status;

		// Title and Tab bar
		const tabTitles = TABS.map((t, idx) => {
			const active = t.id === this.tab;
			const text = `[${idx + 1}] ${t.label}`;
			return active ? theme.bold(theme.fg("accent", text)) : theme.fg("dim", text);
		}).join("   ");
		lines.push(truncateToWidth(`${theme.bold("Voice Input (Whisper STT)")}   ${tabTitles}`, width));
		lines.push("");

		if (!s) {
			if (this.error) {
				lines.push(truncateToWidth(theme.fg("error", `Error: ${this.error}`), width));
			} else {
				lines.push(truncateToWidth(theme.fg("dim", "Loading voice input status…"), width));
			}
			lines.push("");
			lines.push(truncateToWidth(theme.fg("dim", "Esc or q to close"), width));
			return lines;
		}

		// Indicator banner
		const widget = statusWidget(s, s.handsfree, s.listening);
		if (widget && widget.length > 0) {
			const isPaused = s.handsfree?.on && s.handsfree.state === "paused";
			const color = isPaused ? "warning" : "error";
			lines.push(truncateToWidth(theme.bold(theme.fg(color, widget[0] ?? "")), width));
		} else {
			lines.push(truncateToWidth(theme.fg("dim", "○ hands-free off · microphone idle"), width));
		}

		// Status details
		const srvColor = s.server === "up" ? "success" : "warning";
		const lockText = s.tts_lock.held ? `held by ${s.tts_lock.host || "?"}` : "free";
		lines.push(
			truncateToWidth(
				`model ${s.model} · ${s.language} · recorder ${s.recorder} · server ${theme.fg(srvColor, s.server)}${s.server_backend ? ` (${s.server_backend})` : ""} · TTS lock ${lockText}`,
				width,
			),
		);

		// Problems if any
		if (!s.whisper_cli) lines.push(truncateToWidth(theme.fg("error", "⚠ whisper-cli not found (brew install whisper-cpp)"), width));
		if (s.recorder === "none") lines.push(truncateToWidth(theme.fg("error", "⚠ no recorder found (brew install ffmpeg)"), width));
		if (!s.model_installed) lines.push(truncateToWidth(theme.fg("error", `⚠ model ${s.model} is not installed`), width));

		// Busy / Phase / Error / Note
		if (this.busy) {
			lines.push(truncateToWidth(theme.fg("accent", `● ${this.busy}`), width));
		} else if (this.error) {
			lines.push(truncateToWidth(theme.fg("error", `Error: ${this.error}`), width));
		} else if (this.note) {
			lines.push(truncateToWidth(theme.fg("dim", this.note), width));
		}
		lines.push("");

		if (this.tab === "settings") {
			lines.push(truncateToWidth(theme.bold("Quick Actions & Settings"), width));
			for (let i = 0; i < this.settingsRows.length; i++) {
				const r = this.settingsRows[i]!;
				const sel = i === this.cursor.settings;
				const pointer = sel ? theme.bold(theme.fg("accent", "▶ ")) : "  ";
				const label = r.label.padEnd(18);
				const val = r.getDisplay(s);
				const text = `${pointer}${label}: ${val}`;
				lines.push(truncateToWidth(sel ? theme.bold(text) : text, width));
			}

			lines.push("");
			if (s.controls) {
				const hush = (s.controls.hush ?? []).slice(0, 4).join("/");
				const mute = (s.controls.mute ?? []).join("/");
				const unmute = (s.controls.unmute ?? []).join("/");
				const vdown = (s.controls.volume_down ?? []).slice(0, 2).join("/");
				const vup = (s.controls.volume_up ?? []).slice(0, 2).join("/");
				lines.push(truncateToWidth(theme.fg("dim", `Control words: ${hush} (stop) · ${mute} · ${unmute} · ${vdown} · ${vup}`), width));
			}
			const aecText = s.capture_helper ? (s.aec === "off" ? "off" : "available") : "not built (ll-stt build-helper)";
			lines.push(truncateToWidth(theme.fg("dim", `Echo cancellation: ${aecText}`), width));
		} else if (this.tab === "models") {
			lines.push(truncateToWidth(theme.bold("Whisper Models"), width));
			const models = s.models ?? [];
			for (let i = 0; i < models.length; i++) {
				const m = models[i]!;
				const sel = i === this.cursor.models;
				const pointer = sel ? theme.bold(theme.fg("accent", "▶ ")) : "  ";
				const mark = m.active ? theme.fg("success", "●") : m.installed ? "○" : " ";
				const name = m.name.padEnd(12);
				const mb = `${m.mb} MB`.padStart(8);
				const lang = m.english_only ? "English" : "multilingual";
				const action = m.active ? "(active)" : m.installed ? "[Use]" : "[Install & use]";
				const text = `${pointer}${mark} ${name} ${mb}  ${lang.padEnd(14)} ${action}`;
				lines.push(truncateToWidth(sel ? theme.bold(text) : text, width));
			}
		}

		lines.push("");
		lines.push(
			truncateToWidth(
				theme.fg("dim", "Hotkeys: [f] handsfree [l] listen [h] hold [x] stop [c] cancel [k] mic-test [r] refresh [1-2/Tab] tabs [Esc/q] close"),
				width,
			),
		);

		return lines;
	}
}
