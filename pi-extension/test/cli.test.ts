import assert from "node:assert/strict";
import test from "node:test";
import { SttCli, lastLines, resolveProjectDir } from "../src/cli.ts";
import { FakeExec, makeStatus } from "./helpers.ts";

test("resolveProjectDir: LLSTT_PROJECT_DIR wins, ~ expands, default is checkout above package", () => {
	assert.equal(resolveProjectDir({ LLSTT_PROJECT_DIR: "/opt/stt", HOME: "/home/me" }), "/opt/stt");
	assert.equal(resolveProjectDir({ LLSTT_PROJECT_DIR: "~/code/stt", HOME: "/home/me" }), "/home/me/code/stt");
	assert.ok(resolveProjectDir({}).length > 0);
});

test("SttCli.status and handsfree parse CLI JSON", async () => {
	const exec = new FakeExec();
	const cli = new SttCli(exec, "/work/stt");

	const s = await cli.status();
	assert.equal(s.model, "base.en");
	assert.equal(s.server, "up");

	const hf = await cli.handsfree("on");
	assert.equal(hf.on, true);
	assert.equal(hf.state, "listening");
});

test("SttCli.listen invokes CLI with options and returns result", async () => {
	const exec = new FakeExec();
	exec.listenResult = { text: "build the project", model: "base.en" };
	const cli = new SttCli(exec, "/work/stt");

	const r = await cli.listen({ until: "stop", max: 45 });
	assert.equal(r.text, "build the project");
	const calls = exec.cliCalls();
	assert.ok(calls.some((c) => c.includes("listen") && c.includes("--until") && c.includes("stop")));
});

test("SttCli.micTest runs level test and parses result", async () => {
	const exec = new FakeExec();
	const cli = new SttCli(exec, "/work/stt");

	const r = await cli.micTest(3);
	assert.equal(r.verdict, "ok");
	assert.equal(r.peak_db, -12.4);
});

test("SttCli.act throws last error lines on failure", async () => {
	const exec = new FakeExec();
	exec.fail = () => ({ code: 1, stdout: "", stderr: "line 1\nline 2\ncommand failed" });
	const cli = new SttCli(exec, "/work/stt");

	await assert.rejects(
		async () => {
			await cli.act(["mode", "draft"]);
		},
		{ message: /line 2 command failed/ },
	);
});

test("lastLines truncates and joins correctly", () => {
	assert.equal(lastLines("one\ntwo\nthree", 2), "two three");
	assert.equal(lastLines("single", 1), "single");
});
