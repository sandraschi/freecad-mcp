import { create } from "zustand";
import { API_BASE, isTauri } from "../lib/api";
import { type BackendState, INITIAL, onAnswer, onFailure, retryDelay } from "../lib/backendStatus";

const CONNECTED_POLL_MS = 10_000;

export const useBackend = create<BackendState>(() => INITIAL);

let startedAt = 0;
let failures = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
// Each new poll chain outdates the previous one, so only one ever runs.
let chain = 0;

async function poll(mine: number): Promise<void> {
	let next: number;
	try {
		const r = await fetch(`${API_BASE}/api/v1/status`, { signal: AbortSignal.timeout(10_000) });
		if (!r.ok) throw new Error(`HTTP ${r.status}`);
		const status = await r.json();
		if (mine !== chain) return;
		failures = 0;
		next = CONNECTED_POLL_MS;
		useBackend.setState(onAnswer(status));
	} catch {
		if (mine !== chain) return;
		next = retryDelay(failures++);
		useBackend.setState(onFailure(useBackend.getState(), Date.now() - startedAt));
	}
	timer = setTimeout(() => poll(mine), next);
}

function pollNow(): void {
	clearTimeout(timer);
	failures = 0;
	poll(++chain);
}

/** Started once by AppLayout; pages only read the store. Returns the stop function. */
export function startBackendPolling(): () => void {
	startedAt = Date.now();
	pollNow();

	let stopped = false;
	let unlisten: (() => void) | undefined;
	if (isTauri()) {
		import("@tauri-apps/api/event")
			.then(({ listen }) =>
				listen<string>("backend-status", (e) => {
					if (e.payload === "ready") pollNow();
					else if (e.payload.startsWith("error")) useBackend.setState({ phase: "offline", status: null });
				}),
			)
			.then((u) => {
				if (stopped) u();
				else unlisten = u;
			})
			.catch((e) => console.warn("backend-status events unavailable, polling only", e));
	}

	return () => {
		stopped = true;
		chain++;
		clearTimeout(timer);
		unlisten?.();
	};
}

/** Installed app only: start_backend stops the old server and starts a new one. */
export async function restartBackend(): Promise<void> {
	startedAt = Date.now();
	useBackend.setState(INITIAL);
	try {
		const { invoke } = await import("@tauri-apps/api/core");
		await invoke("start_backend");
		pollNow();
	} catch (e) {
		console.error("Backend restart failed", e);
		useBackend.setState({ phase: "offline", status: null });
	}
}
