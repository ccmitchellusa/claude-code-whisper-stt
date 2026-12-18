// Whisper STT voice input for the Pi coding agent. It reuses the repository's bin/ll-stt CLI and local daemon:
// /listen records from the microphone, transcribes locally with whisper.cpp, and drafts text into the editor (or sends it).
// /listen on|off enables hands-free listening with wake word, echo cancellation, barge-in, and auto-pause.
// /listen-panel opens the Voice Input overlay.
import type { ExtensionAPI, ExtensionCommandContext, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { type Exec, type HandsFreeState, type SttStatus, SttCli, nodeExec, projectDirProblem, resolveProjectDir } from "./cli.ts";
import { type Tab, VoicePanel } from "./panel.ts";
import { formatReason, handsLine, statusLine, statusWidget } from "./text.ts";

const STATUS_KEY = "whisper-stt";
const WIDGET_KEY = "whisper-stt";
const REFRESH_MS = 15000;
const PUMP_MS = 250;
const QUIET_ERRORS = new Set(["nothing_heard", "cancelled"]);
const SUBCOMMANDS = ["on", "off", "hold", "stop", "cancel", "panel", "status"];

export interface Options {
	exec?: Exec;
	projectDir?: string;
	refreshMs?: number;
	pumpMs?: number;
}

export function setup(pi: ExtensionAPI, opts: Options = {}): void {
	const projectDir = opts.projectDir ?? resolveProjectDir();
	const cli = new SttCli(opts.exec ?? nodeExec(), projectDir);
	const problem = projectDirProblem(projectDir);

	let status: SttStatus | undefined;
	let handsfreeState: HandsFreeState | null = null;
	let ui: ExtensionContext | undefined;
	let refreshTimer: ReturnType<typeof setInterval> | undefined;
	let pumpTimer: ReturnType<typeof setInterval> | undefined;
	let handsOn = false;
	let listening = false;
	let delivering = false;

	const showIndicators = (ctx: ExtensionContext | undefined) => {
		if (!ctx) return;
		try {
			ctx.ui.setStatus(STATUS_KEY, statusLine(status, listening));
			ctx.ui.setWidget(WIDGET_KEY, statusWidget(status, handsfreeState, listening));
		} catch {
			// Context may be stale after session replacement; re-established on session_start.
		}
	};

	async function refresh(ctx: ExtensionContext | undefined): Promise<void> {
		if (problem || !ctx) return;
		try {
			status = await cli.status();
			if (status.handsfree) {
				handsfreeState = status.handsfree;
				if (status.handsfree.on && !handsOn) handsOn = true;
			}
			showIndicators(ctx);
		} catch {
			// Keep previous status; next refresh retries.
		}
	}

	async function deliver(ctx: ExtensionContext, text: string, mode: "draft" | "send"): Promise<void> {
		const trimmed = text.trim();
		if (!trimmed) return;

		if (mode === "send") {
			pi.sendUserMessage(trimmed);
			ctx.ui.notify(`Sent: ${trimmed.slice(0, 100)}`, "info");
			return;
		}

		const current = ctx.ui.getEditorText ? ctx.ui.getEditorText() : "";
		const lead = current !== "" && !/\s$/.test(current) ? " " : "";
		const combined = current ? `${current}${lead}${trimmed}` : trimmed;
		ctx.ui.setEditorText(combined);
		ctx.ui.notify("Transcript inserted into editor.", "info");
	}

	async function listenJob(ctx: ExtensionContext, until?: string): Promise<void> {
		if (listening) return;
		listening = true;
		showIndicators(ctx);
		try {
			if (problem) {
				ctx.ui.notify(`Whisper STT: ${problem}`, "error");
				return;
			}
			const maxSec = status?.max_seconds ?? 30;
			const res = await cli.listen({ until, max: maxSec }, (maxSec + 60) * 1000);
			if (res.error) {
				if (QUIET_ERRORS.has(res.error.code)) {
					ctx.ui.notify(res.error.message, "info");
				} else {
					ctx.ui.notify(res.error.message, "error");
				}
			} else if (res.text) {
				await deliver(ctx, res.text, status?.mode ?? "draft");
			}
		} catch (err) {
			ctx.ui.notify(`Listen failed: ${(err as Error).message}`, "error");
		} finally {
			listening = false;
			await refresh(ctx);
			showIndicators(ctx);
		}
	}

	async function pumpHands(ctx: ExtensionContext | undefined): Promise<void> {
		if (!handsOn || delivering || !ctx || problem) return;
		delivering = true;
		try {
			const dataDir = status?.data_dir;
			if (!dataDir) return;

			const hs = cli.readHandsfreeState(dataDir);
			if (hs) {
				const beforeOn = handsfreeState?.on;
				handsfreeState = hs;
				if (!hs.on && beforeOn) {
					handsOn = false;
					ctx.ui.notify(`Hands-free off: ${formatReason(hs.reason)}`, "info");
				}
				showIndicators(ctx);
			}

			const items = cli.readInbox(dataDir);
			for (const text of items) {
				await deliver(ctx, text, status?.mode ?? "draft");
			}
		} finally {
			delivering = false;
		}
	}

	async function handsFreeToggle(ctx: ExtensionContext, on: boolean): Promise<string> {
		if (problem) {
			ctx.ui.notify(`Whisper STT: ${problem}`, "error");
			return `Whisper STT: ${problem}`;
		}
		try {
			const res = await cli.handsfree(on ? "on" : "off");
			if (res.error) {
				ctx.ui.notify(`Hands-free failed: ${res.error.message}`, "error");
				return `Hands-free failed: ${res.error.message}`;
			}
			await refresh(ctx);
			if (on) {
				handsOn = Boolean(res.on);
				handsfreeState = res;
				showIndicators(ctx);
				const s = status;
				const gate = s?.wake === "always" ? "every utterance becomes a prompt" : `start with "${(s?.wake_words?.[0] ?? "claude").replace(/^./, (c) => c.toUpperCase())}, …"`;
				const duplex = res.duplex === "full" ? "echo-cancelled, you can talk over agent" : "half duplex: muted while agent speaks";
				return res.on ? `Hands-free on (${duplex}); ${gate}. /listen off to stop.` : `Hands-free did not start: ${res.reason ?? "unknown"}`;
			}
			handsOn = false;
			handsfreeState = null;
			showIndicators(ctx);
			return res.stopped ? "Hands-free off." : "Hands-free was not on.";
		} catch (e) {
			const msg = `Hands-free failed: ${(e as Error).message}`;
			ctx.ui.notify(msg, "error");
			return msg;
		}
	}

	async function toggle(ctx: ExtensionContext, until?: string): Promise<string> {
		if (listening) {
			await cli.stop();
			return "Finishing the recording…";
		}
		void listenJob(ctx, until);
		return until === "stop" ? "Listening until /listen again (or the time limit)." : "Listening… pause to finish, or /listen again.";
	}

	const stopTimers = () => {
		if (refreshTimer) clearInterval(refreshTimer);
		if (pumpTimer) clearInterval(pumpTimer);
		refreshTimer = undefined;
		pumpTimer = undefined;
	};

	pi.on("session_start", async (_event, ctx) => {
		ui = ctx;
		stopTimers();
		if (problem) {
			if (ctx.hasUI) ctx.ui.notify(`Whisper STT: ${problem}`, "warning");
			return;
		}
		await refresh(ctx);
		if (status?.handsfree?.on) {
			handsOn = true;
			handsfreeState = status.handsfree;
			showIndicators(ctx);
		}
		refreshTimer = setInterval(() => void refresh(ui), opts.refreshMs ?? REFRESH_MS);
		refreshTimer.unref?.();
		pumpTimer = setInterval(() => void pumpHands(ui), opts.pumpMs ?? PUMP_MS);
		pumpTimer.unref?.();
	});

	pi.on("session_shutdown", async (event) => {
		stopTimers();
		ui = undefined;
		if (!problem && handsOn && event.reason === "quit") {
			try {
				await cli.handsfree("off");
			} catch {
				// CLI session timeout is fallback.
			}
			handsOn = false;
		}
	});

	const guard = (ctx: ExtensionContext): boolean => {
		if (!problem) return true;
		ctx.ui.notify(`Whisper STT: ${problem}`, "error");
		return false;
	};

	async function openPanel(ctx: ExtensionCommandContext, tab: Tab = "settings"): Promise<void> {
		if (!guard(ctx)) return;
		if (ctx.mode !== "tui") {
			ctx.ui.notify("The Voice Input overlay requires interactive TUI mode; use /listen here.", "warning");
			return;
		}
		await ctx.ui.custom<void>(
			(tui, theme, _keybindings, done) =>
				new VoicePanel({
					api: cli,
					theme,
					tab,
					initial: status,
					requestRender: () => tui.requestRender(),
					rows: () => tui.terminal?.rows ?? 30,
					done: () => done(),
					onStatus: (s) => {
						status = s;
						showIndicators(ctx);
					},
					onListen: async (until) => {
						void listenJob(ctx, until);
					},
				}),
			{ overlay: true, overlayOptions: { anchor: "center", width: "80%", minWidth: 60, maxHeight: "90%" } },
		);
		await refresh(ctx);
	}

	pi.registerCommand("listen", {
		description: "Speak a prompt: record, transcribe locally, review in editor (or send)",
		getArgumentCompletions: (prefix: string) => {
			const word = prefix.trim();
			const items = SUBCOMMANDS.filter((s) => s.startsWith(word)).map((v) => ({ value: v, label: v }));
			return items.length > 0 ? items : null;
		},
		handler: async (args, ctx) => {
			if (!guard(ctx)) return;
			const sub = (args ?? "").trim();
			if (sub === "panel") return openPanel(ctx, "settings");
			if (sub === "status") {
				await refresh(ctx);
				const s = status;
				const info = s ? `Model: ${s.model} · Mode: ${s.mode} · Server: ${s.server} · Hands-free: ${s.handsfree?.on ? "on" : "off"}` : "No status";
				ctx.ui.notify(info, "info");
				return;
			}
			if (sub === "cancel") {
				await cli.cancel();
				ctx.ui.notify("Listening cancelled.", "info");
				return;
			}
			if (sub === "stop") {
				await cli.stop();
				ctx.ui.notify("Finishing recording…", "info");
				return;
			}
			if (sub === "on" || sub === "off") {
				const msg = await handsFreeToggle(ctx, sub === "on");
				ctx.ui.notify(msg, "info");
				return;
			}
			if (handsOn) {
				ctx.ui.notify("Hands-free is on: just speak (/listen off to stop).", "info");
				return;
			}
			const msg = await toggle(ctx, sub === "hold" ? "stop" : undefined);
			ctx.ui.notify(msg, "info");
		},
	});

	pi.registerCommand("listen-panel", {
		description: "Open Voice Input settings overlay: status, model, mic test, mode, hands-free",
		handler: async (_args, ctx) => openPanel(ctx, "settings"),
	});

	pi.registerShortcut("ctrl+shift+l", {
		description: "Push to talk: start or finish recording",
		handler: async (ctx) => {
			if (!guard(ctx)) return;
			if (handsOn) {
				ctx.ui.notify("Hands-free is on: speak freely (/listen off to stop).", "info");
				return;
			}
			const msg = await toggle(ctx);
			ctx.ui.notify(msg, "info");
		},
	});
}

export default function (pi: ExtensionAPI): void {
	setup(pi);
}
