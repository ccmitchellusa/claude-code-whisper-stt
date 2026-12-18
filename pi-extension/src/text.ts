import type { HandsFreeState, SttStatus } from "./cli.ts";

export const REASONS: Record<string, string> = {
	screen_locked: "screen locked",
	pause_file: "orchestration paused",
	max_session: "session time limit reached",
	stopped: "turned off",
	exited: "stopped unexpectedly",
};

export function formatReason(reason: string | undefined): string {
	if (!reason) return "unknown";
	return REASONS[reason] ?? reason;
}

export function handsLine(h: HandsFreeState | null | undefined): string | undefined {
	if (!h || !h.on) return undefined;
	if (h.state === "paused") return `mic: hands-free paused (${formatReason(h.reason)})`;
	return `mic: hands-free ${h.duplex === "full" ? "listening" : "listening (half duplex)"}`;
}

export function statusLine(s: SttStatus | undefined, listening = false): string | undefined {
	if (listening) return "mic: listening… (/listen again to finish)";
	if (s?.handsfree?.on) return handsLine(s.handsfree);
	return undefined;
}

export function statusWidget(s: SttStatus | undefined, hs: HandsFreeState | null | undefined, listening = false): string[] | undefined {
	if (listening) {
		return ["● LISTENING: microphone open · pause or /listen to finish"];
	}
	const h = hs ?? s?.handsfree;
	if (!h || !h.on) return undefined;
	const until = h.ends_at ? new Date(h.ends_at * 1000).toTimeString().slice(0, 5) : "";
	if (h.state === "paused") {
		return [`❚❚ HANDS-FREE PAUSED: ${formatReason(h.reason)} (resumes by itself${until ? `; off at ${until}` : ""})`];
	}
	const duplex = h.duplex === "full" ? "echo-cancelled, barge-in on" : "half duplex (muted while TTS speaks)";
	const gate = h.wake === "always" ? "every utterance" : `wake word "${h.wake_words?.[0] ?? "claude"}"`;
	const offStr = until ? ` · off at ${until}` : "";
	const stats = ` · ${h.accepted ?? 0}/${h.utterances ?? 0} accepted`;
	return [`● HANDS-FREE ON: microphone open · ${duplex} · ${gate}${offStr}${stats}`];
}

export function splitArgs(text: string): string[] {
	const out: string[] = [];
	let cur = "";
	let quote = "";
	for (let i = 0; i < text.length; i++) {
		const c = text[i];
		if (quote) {
			if (c === quote) quote = "";
			else cur += c;
		} else if (c === '"' || c === "'") {
			quote = c;
		} else if (/\s/.test(c)) {
			if (cur) {
				out.push(cur);
				cur = "";
			}
		} else {
			cur += c;
		}
	}
	if (cur) out.push(cur);
	return out;
}

export function cycle<T>(list: readonly T[], current: T, step = 1): T {
	const idx = list.indexOf(current);
	if (idx === -1) return list[0] ?? current;
	const next = (idx + step + list.length) % list.length;
	return list[next] ?? current;
}
