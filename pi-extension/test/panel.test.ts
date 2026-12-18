import assert from "node:assert/strict";
import test from "node:test";
import { visibleWidth } from "@earendil-works/pi-tui";
import { VoicePanel } from "../src/panel.ts";
import { FakeExec, fakeTheme, makeStatus, tick } from "./helpers.ts";

const KEY = {
	up: "\x1b[A",
	down: "\x1b[B",
	right: "\x1b[C",
	left: "\x1b[D",
	enter: "\r",
	esc: "\x1b",
	tab: "\t",
	shiftTab: "\x1b[Z",
};

test("VoicePanel renders status, banner, settings and fits width", async () => {
	const exec = new FakeExec();
	const renders = { count: 0 };
	let doneCalled = false;

	const panel = new VoicePanel({
		api: {
			status: () => exec.run("bash", ["/work/bin/ll-stt", "status"]).then((r) => JSON.parse(r.stdout)),
			act: (args) => exec.run("bash", ["/work/bin/ll-stt", ...args]).then((r) => r.stdout),
			handsfree: (act) => exec.run("bash", ["/work/bin/ll-stt", "handsfree", act]).then((r) => JSON.parse(r.stdout)),
			micTest: () => exec.run("bash", ["/work/bin/ll-stt", "mic-test"]).then((r) => JSON.parse(r.stdout)),
			stop: () => exec.run("bash", ["/work/bin/ll-stt", "stop"]).then(() => {}),
			cancel: () => exec.run("bash", ["/work/bin/ll-stt", "cancel"]).then(() => {}),
		},
		theme: fakeTheme,
		requestRender: () => renders.count++,
		done: () => {
			doneCalled = true;
		},
		initial: exec.status,
	});

	await panel.idle();
	const lines = panel.render(80);
	assert.ok(lines.length > 5);
	assert.ok(lines.some((l) => l.includes("Voice Input (Whisper STT)")));
	assert.ok(lines.some((l) => l.includes("Hands-free")));
	for (const l of lines) {
		assert.ok(visibleWidth(l) <= 80, `fits 80: ${l}`);
	}

	panel.handleInput("q");
	assert.equal(doneCalled, true);
});

test("VoicePanel switches tabs between Settings and Models", async () => {
	const exec = new FakeExec();
	const panel = new VoicePanel({
		api: {
			status: async () => exec.status,
			act: async (args) => `ok ${args.join(" ")}`,
			handsfree: async (act) => ({ on: act === "on", state: act === "on" ? "listening" : "off" }),
			micTest: async () => ({ verdict: "ok" }),
			stop: async () => {},
			cancel: async () => {},
		},
		theme: fakeTheme,
		requestRender: () => {},
		done: () => {},
		initial: exec.status,
	});

	await panel.idle();
	let lines = panel.render(80);
	assert.ok(lines.some((l) => l.includes("Quick Actions & Settings")));

	panel.handleInput("2");
	lines = panel.render(80);
	assert.ok(lines.some((l) => l.includes("Whisper Models")));
	assert.ok(lines.some((l) => l.includes("base.en")));

	panel.handleInput("1");
	lines = panel.render(80);
	assert.ok(lines.some((l) => l.includes("Quick Actions & Settings")));
});

test("VoicePanel toggles hands-free with hotkey f", async () => {
	const exec = new FakeExec();
	const panel = new VoicePanel({
		api: {
			status: async () => exec.status,
			act: async (args) => `ok ${args.join(" ")}`,
			handsfree: async (act) => {
				const on = act === "on";
				exec.status.handsfree = { on, state: on ? "listening" : "off" };
				return exec.status.handsfree;
			},
			micTest: async () => ({ verdict: "ok" }),
			stop: async () => {},
			cancel: async () => {},
		},
		theme: fakeTheme,
		requestRender: () => {},
		done: () => {},
		initial: exec.status,
	});

	await panel.idle();
	assert.equal(exec.status.handsfree?.on, undefined);

	panel.handleInput("f");
	await panel.idle();
	assert.equal(exec.status.handsfree?.on, true);

	panel.handleInput("f");
	await panel.idle();
	assert.equal(exec.status.handsfree?.on, false);
});

test("VoicePanel navigates settings and toggles mode", async () => {
	const exec = new FakeExec();
	const panel = new VoicePanel({
		api: {
			status: async () => exec.status,
			act: async (args) => {
				if (args[0] === "mode") exec.status.mode = args[1] as "draft" | "send";
				return `mode ${args[1]}`;
			},
			handsfree: async () => ({ on: false, state: "off" }),
			micTest: async () => ({ verdict: "ok" }),
			stop: async () => {},
			cancel: async () => {},
		},
		theme: fakeTheme,
		requestRender: () => {},
		done: () => {},
		initial: exec.status,
	});

	await panel.idle();
	// cursor index 4 is "mode"
	panel.handleInput(KEY.down); // 1 listen
	panel.handleInput(KEY.down); // 2 hold
	panel.handleInput(KEY.down); // 3 mictest
	panel.handleInput(KEY.down); // 4 mode

	panel.handleInput(KEY.enter);
	await panel.idle();
	assert.equal(exec.status.mode, "send");

	panel.handleInput(KEY.enter);
	await panel.idle();
	assert.equal(exec.status.mode, "draft");
});

test("VoicePanel selects model on Models tab", async () => {
	const exec = new FakeExec();
	const panel = new VoicePanel({
		api: {
			status: async () => exec.status,
			act: async (args) => {
				if (args[0] === "models" && args[1] === "use") {
					exec.status.model = args[2]!;
					exec.status.models = exec.status.models.map((m) => ({ ...m, active: m.name === args[2] }));
				}
				return `Using ${args[2]}`;
			},
			handsfree: async () => ({ on: false, state: "off" }),
			micTest: async () => ({ verdict: "ok" }),
			stop: async () => {},
			cancel: async () => {},
		},
		theme: fakeTheme,
		requestRender: () => {},
		done: () => {},
		initial: exec.status,
	});

	await panel.idle();
	panel.handleInput("2"); // switch to Models tab
	// Index 0 in models is "tiny.en"
	panel.handleInput(KEY.enter);
	await panel.idle();
	assert.equal(exec.status.model, "tiny.en");
});
