import { expect, test } from "bun:test";
import { INITIAL, onAnswer, onFailure, retryDelay, STARTUP_GRACE_MS } from "../src/lib/backendStatus";

const ready = { freecad_ok: true, freecad_version: "FreeCAD 26.3.0", bridge_mode: "subprocess" };

test("a failed first request means starting, never 'FreeCAD not detected'", () => {
	const s = onFailure(INITIAL, 2000);
	expect(s.phase).toBe("starting");
	expect(s.status).toBeNull();
});

test("an answer shows FreeCAD as ready", () => {
	const s = onAnswer(ready);
	expect(s.phase).toBe("connected");
	expect(s.status?.freecad_ok).toBe(true);
});

test("a backend that never answers, or stops answering, is offline", () => {
	expect(onFailure(INITIAL, STARTUP_GRACE_MS).phase).toBe("offline");
	const lost = onFailure(onAnswer(ready), 5000);
	expect(lost.phase).toBe("offline");
	expect(lost.status).toBeNull();
});

test("retries back off from 1 s to 16 s", () => {
	expect([0, 1, 2, 3, 4, 9].map(retryDelay)).toEqual([1000, 2000, 4000, 8000, 16000, 16000]);
});
