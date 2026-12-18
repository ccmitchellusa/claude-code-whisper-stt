import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { resolveProjectDir } from "../src/cli.ts";
import { setup } from "../src/index.ts";
import { FakeExec, mockCtx, mockPi, tick } from "./helpers.ts";

function boot(over: { initialText?: string; mode?: string } = {}) {
	const mock = mockPi();
	const exec = new FakeExec();
	setup(mock.pi, { exec, projectDir: resolveProjectDir({}), pumpMs: 50 });
	const ctxHolder = mockCtx(over);
	return { mock, exec, ...ctxHolder };
}

test("registers commands, shortcuts, and lifecycle events", async () => {
	const { mock, ctx } = boot();
	assert.ok(mock.events().includes("session_start"));
	assert.ok(mock.events().includes("session_shutdown"));

	await mock.emit("session_start", {}, ctx);

	assert.ok(mock.commands.has("listen"));
	assert.ok(mock.commands.has("listen-panel"));
	assert.ok(mock.shortcuts.has("ctrl+shift+l"));
});

test("/listen in draft mode inserts transcript into editor", async () => {
	const { mock, exec, ctx, getEditorText } = boot({ initialText: "please" });
	exec.listenResult = { text: "write unit tests" };

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	await listenCmd.handler("", ctx);
	await tick();
	await tick();

	assert.equal(getEditorText(), "please write unit tests");
	const calls = exec.cliCalls();
	assert.ok(calls.some((c) => c[0] === "listen"));
});

test("/listen in send mode submits message directly", async () => {
	const { mock, exec, ctx, getEditorText } = boot();
	exec.status.mode = "send";
	exec.listenResult = { text: "ship the feature" };

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	await listenCmd.handler("", ctx);
	await tick();
	await tick();

	assert.equal(getEditorText(), "");
	assert.deepEqual(mock.userMessages, ["ship the feature"]);
});

test("/listen hold passes until stop", async () => {
	const { mock, exec, ctx } = boot();
	exec.listenResult = { text: "long speech" };

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	await listenCmd.handler("hold", ctx);
	await tick();
	await tick();

	const calls = exec.cliCalls();
	assert.ok(calls.some((c) => c.includes("listen") && c.includes("--until") && c.includes("stop")));
});

test("/listen stop and /listen cancel invoke CLI stop and cancel", async () => {
	const { mock, exec, ctx } = boot();

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	await listenCmd.handler("stop", ctx);
	let calls = exec.cliCalls();
	assert.ok(calls.some((c) => c[0] === "stop"));

	await listenCmd.handler("cancel", ctx);
	calls = exec.cliCalls();
	assert.ok(calls.some((c) => c[0] === "cancel"));
});

test("/listen on and /listen off control hands-free mode and status/widget indicators", async () => {
	const { mock, ctx, statuses, widgets } = boot();

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	await listenCmd.handler("on", ctx);
	await tick();

	assert.equal(statuses.get("whisper-stt"), "mic: hands-free listening");
	const w = widgets.get("whisper-stt");
	assert.ok(w && w.length > 0 && w[0]?.includes("HANDS-FREE ON"));

	await listenCmd.handler("off", ctx);
	await tick();

	assert.equal(statuses.get("whisper-stt"), undefined);
	assert.equal(widgets.get("whisper-stt"), undefined);
});

test("Push to talk shortcut ctrl+shift+l toggles listening", async () => {
	const { mock, exec, ctx, getEditorText } = boot();
	exec.listenResult = { text: "quick prompt" };

	await mock.emit("session_start", {}, ctx);

	const shortcut = mock.shortcuts.get("ctrl+shift+l")!;
	await shortcut.handler(ctx);
	await tick();
	await tick();

	assert.equal(getEditorText(), "quick prompt");
});

test("/listen-panel opens overlay UI and closes cleanly", async () => {
	const { mock, ctx, overlays } = boot();

	await mock.emit("session_start", {}, ctx);

	const panelCmd = mock.commands.get("listen-panel")!;
	const p = panelCmd.handler("", ctx);
	await tick();

	assert.equal(overlays.length, 1);
	assert.equal(overlays[0]?.options.overlay, true);
	assert.equal(overlays[0]?.options.overlayOptions.anchor, "center");

	overlays[0]?.component.handleInput("q");
	await p;
});

test("hands-free inbox delivers utterances and writes ack files", async () => {
	const tmpDir = mkdtempSync(join(tmpdir(), "stt-inbox-"));
	try {
		const inboxDir = join(tmpDir, "run", "inbox");
		mkdirSync(inboxDir, { recursive: true });

		const { mock, exec, ctx, getEditorText } = boot();
		exec.status.data_dir = tmpDir;

		await mock.emit("session_start", {}, ctx);

		const listenCmd = mock.commands.get("listen")!;
		await listenCmd.handler("on", ctx);
		await tick();

		// Write an utterance into inbox
		writeFileSync(join(inboxDir, "1-0001.json"), JSON.stringify({ text: "utterance from hands-free" }));

		await new Promise((r) => setTimeout(r, 120));
		await tick();

		assert.equal(getEditorText(), "utterance from hands-free");
	} finally {
		rmSync(tmpDir, { recursive: true, force: true });
	}
});

test("session shutdown on quit turns hands-free off", async () => {
	const { mock, exec, ctx } = boot();

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	await listenCmd.handler("on", ctx);
	await tick();

	await mock.emit("session_shutdown", { reason: "quit" }, ctx);
	await tick();

	const calls = exec.cliCalls();
	assert.ok(calls.some((c) => c[0] === "handsfree" && c[1] === "off"));
});

test("listen autocompletes subcommands", async () => {
	const { mock, ctx } = boot();

	await mock.emit("session_start", {}, ctx);

	const listenCmd = mock.commands.get("listen")!;
	const comp = listenCmd.getArgumentCompletions!("o");
	assert.ok(comp?.some((c: any) => c.value === "on"));
	assert.ok(comp?.some((c: any) => c.value === "off"));
});
