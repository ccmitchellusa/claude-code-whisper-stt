// Thin client over the repository's bin/ll-stt CLI and scripts. Audio capture, Whisper transcription,
// and hands-free processing run through the CLI and daemon; this module handles execution and typed data exchange.
import { spawn } from "node:child_process";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export interface ModelInfo {
	name: string;
	mb: number;
	english_only: boolean;
	license: string;
	description: string;
	installed: boolean;
	active: boolean;
}

export interface HandsFreeState {
	on: boolean;
	state: "listening" | "paused" | "off";
	reason?: string;
	aec?: boolean;
	duplex?: "full" | "half";
	capture?: string;
	pid?: number;
	started?: number;
	ends_at?: number;
	wake?: "wake" | "always";
	wake_words?: string[];
	utterances?: number;
	accepted?: number;
	ignored?: number;
	barge_ins?: number;
}

export interface SttStatus {
	model: string;
	model_installed: boolean;
	language: string;
	mode: "draft" | "send";
	listen_until: "silence" | "stop";
	max_seconds: number;
	silence_seconds: number;
	recorder: string;
	input_device: string;
	whisper_cli: string | null;
	whisper_server: string | null;
	server: "up" | "down";
	server_backend: string | null;
	endpoint: string;
	listening: boolean;
	tts_policy: "stop" | "wait" | "ignore";
	tts_lock: { held: boolean; host: string };
	config: string;
	data_dir: string;
	handsfree?: HandsFreeState;
	capture_helper?: string | null;
	aec?: "auto" | "on" | "off";
	wake?: "wake" | "always";
	wake_words?: string[];
	barge_in?: "pause" | "duck" | "stop" | "off";
	controls?: {
		hush?: string[];
		mute?: string[];
		unmute?: string[];
		volume_down?: string[];
		volume_up?: string[];
	} | null;
	models: ModelInfo[];
}

export interface ListenResult {
	text?: string;
	model?: string;
	audio_seconds?: number;
	transcribe_ms?: number;
	backend?: string;
	error?: { code: string; message: string };
}

export interface MicTestResult {
	verdict?: string;
	peak_db?: number;
	noise_db?: number;
	speech?: boolean;
	recorder?: string;
	seconds?: number;
	error?: { code: string; message: string };
}

export interface RunOptions {
	input?: string;
	timeoutMs?: number;
	env?: Record<string, string>;
}

export interface RunResult {
	code: number;
	stdout: string;
	stderr: string;
}

export interface Exec {
	run(cmd: string, args: string[], opts?: RunOptions): Promise<RunResult>;
	spawnDetached(cmd: string, args: string[], opts?: { input?: string; env?: Record<string, string> }): void;
}

export const HOST = "pi";

export function resolveProjectDir(env: Record<string, string | undefined> = process.env): string {
	const fromEnv = (env.LLSTT_PROJECT_DIR ?? "").trim();
	if (fromEnv) return resolve(fromEnv.replace(/^~(?=$|\/)/, env.HOME ?? "~"));
	return resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
}

export function scriptPath(projectDir: string): string {
	return join(projectDir, "bin", "ll-stt");
}

export function projectDirProblem(projectDir: string): string | undefined {
	return existsSync(scriptPath(projectDir))
		? undefined
		: `claude-code-whisper-stt not found at ${projectDir} (set LLSTT_PROJECT_DIR to the checkout folder)`;
}

export function nodeExec(baseEnv: NodeJS.ProcessEnv = process.env): Exec {
	const env = { ...baseEnv, LLSTT_HOST: HOST };
	return {
		run(cmd, args, opts = {}) {
			return new Promise<RunResult>((done) => {
				let stdout = "";
				let stderr = "";
				let settled = false;
				const finish = (r: RunResult) => {
					if (settled) return;
					settled = true;
					clearTimeout(timer);
					done(r);
				};
				const child = spawn(cmd, args, { env: { ...env, ...opts.env }, stdio: ["pipe", "pipe", "pipe"] });
				const timer = setTimeout(() => {
					child.kill("SIGKILL");
					finish({ code: 124, stdout, stderr: `${stderr}timed out` });
				}, opts.timeoutMs ?? 15000);
				child.stdout.on("data", (d) => (stdout += d));
				child.stderr.on("data", (d) => (stderr += d));
				child.on("error", (e) => finish({ code: 127, stdout, stderr: String(e.message) }));
				child.on("close", (code) => finish({ code: code ?? 1, stdout, stderr }));
				child.stdin.on("error", () => undefined);
				child.stdin.end(opts.input ?? "");
			});
		},
		spawnDetached(cmd, args, opts = {}) {
			try {
				const child = spawn(cmd, args, { env: { ...env, ...opts.env }, stdio: ["pipe", "ignore", "ignore"], detached: true });
				child.on("error", () => undefined);
				child.stdin.on("error", () => undefined);
				child.stdin.end(opts.input ?? "");
				child.unref();
			} catch {
				// Detached process start is best effort.
			}
		},
	};
}

export class SttCli {
	readonly projectDir: string;
	private readonly exec: Exec;
	private readonly script: string;

	constructor(exec: Exec, projectDir: string) {
		this.exec = exec;
		this.projectDir = projectDir;
		this.script = scriptPath(projectDir);
	}

	run(args: string[], timeoutMs = 15000): Promise<RunResult> {
		return this.exec.run("bash", [this.script, ...args], { timeoutMs });
	}

	async act(args: string[], timeoutMs = 15000): Promise<string> {
		const r = await this.run(args, timeoutMs);
		if (r.code !== 0) throw new Error(lastLines(r.stderr || r.stdout || `${args[0]} failed`, 2));
		return r.stdout.trim();
	}

	async status(): Promise<SttStatus> {
		const r = await this.run(["status", "--json"]);
		if (r.code !== 0) throw new Error(lastLines(r.stderr || r.stdout || "status failed", 2));
		return JSON.parse(r.stdout) as SttStatus;
	}

	async listen(opts: { until?: string; max?: number } = {}, timeoutMs = 45000): Promise<ListenResult> {
		const args = ["listen", "--json"];
		if (opts.until) args.push("--until", opts.until);
		if (opts.max) args.push("--max", String(opts.max));
		const r = await this.run(args, timeoutMs);
		if (r.code !== 0 && !r.stdout.trim()) {
			throw new Error(lastLines(r.stderr || r.stdout || "listen failed", 2));
		}
		try {
			return JSON.parse(r.stdout) as ListenResult;
		} catch {
			throw new Error(lastLines(r.stderr || r.stdout || "listen failed to parse", 2));
		}
	}

	async stop(): Promise<void> {
		await this.run(["stop"], 5000);
	}

	async cancel(): Promise<void> {
		await this.run(["cancel"], 5000);
	}

	async handsfree(action: "on" | "off" | "status"): Promise<HandsFreeState & { stopped?: boolean; error?: { message: string } }> {
		const r = await this.run(["handsfree", action, "--json"], 30000);
		if (r.code !== 0 && !r.stdout.trim()) {
			throw new Error(lastLines(r.stderr || r.stdout || "handsfree failed", 2));
		}
		try {
			return JSON.parse(r.stdout) as HandsFreeState & { stopped?: boolean; error?: { message: string } };
		} catch {
			throw new Error(lastLines(r.stderr || r.stdout || "handsfree failed to parse", 2));
		}
	}

	async micTest(seconds = 3): Promise<MicTestResult> {
		const r = await this.run(["mic-test", "--json", "--seconds", String(seconds)], 30000);
		if (r.code !== 0 && !r.stdout.trim()) {
			throw new Error(lastLines(r.stderr || r.stdout || "mic-test failed", 2));
		}
		try {
			return JSON.parse(r.stdout) as MicTestResult;
		} catch {
			throw new Error(lastLines(r.stderr || r.stdout || "mic-test failed to parse", 2));
		}
	}

	readHandsfreeState(dataDir: string): HandsFreeState | null {
		try {
			const p = join(dataDir, "run", "handsfree.json");
			if (!existsSync(p)) return null;
			return JSON.parse(readFileSync(p, "utf-8")) as HandsFreeState;
		} catch {
			return null;
		}
	}

	readInbox(dataDir: string): string[] {
		const inboxDir = join(dataDir, "run", "inbox");
		try {
			if (!existsSync(inboxDir)) return [];
			const names = readdirSync(inboxDir);
			const set = new Set(names);
			const jsonFiles = names
				.filter((n) => n.endsWith(".json") && !set.has(n.replace(/\.json$/, ".ack")))
				.sort();
			const texts: string[] = [];
			for (const file of jsonFiles) {
				const full = join(inboxDir, file);
				const ack = join(inboxDir, file.replace(/\.json$/, ".ack"));
				try {
					const data = JSON.parse(readFileSync(full, "utf-8")) as { text?: string };
					writeFileSync(ack, "");
					const t = (data.text ?? "").trim();
					if (t) texts.push(t);
				} catch {
					// Corrupt inbox file; mark ack so it is not retried endlessly.
					try {
						writeFileSync(ack, "");
					} catch {
						// ignore
					}
				}
			}
			return texts;
		} catch {
			return [];
		}
	}
}

export function lastLines(text: string, n: number): string {
	return text.trim().split("\n").slice(-n).join(" ").slice(0, 200);
}
