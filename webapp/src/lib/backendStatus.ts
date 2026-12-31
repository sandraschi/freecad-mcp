/** Backend reachability, kept apart from "is FreeCAD installed".
 *
 * The installed app opens its window about 20 s before its server listens. A request
 * that fails says nothing about FreeCAD; only an answer from the server does.
 */
export interface BackendStatus {
	freecad_ok: boolean;
	freecad_version?: string | null;
	bridge_mode?: string;
}

export interface BackendState {
	phase: "starting" | "connected" | "offline";
	/** The server's last answer; null while it does not answer. */
	status: BackendStatus | null;
}

export const INITIAL: BackendState = { phase: "starting", status: null };

/** How long an unanswered start counts as "starting" before it counts as offline. */
export const STARTUP_GRACE_MS = 60_000;

export function onAnswer(status: BackendStatus): BackendState {
	return { phase: "connected", status };
}

export function onFailure(prev: BackendState, elapsedMs: number): BackendState {
	const starting = prev.phase === "starting" && elapsedMs < STARTUP_GRACE_MS;
	return { phase: starting ? "starting" : "offline", status: null };
}

/** 1, 2, 4, 8, 16 s, then every 16 s. */
export function retryDelay(failures: number): number {
	return 1000 * 2 ** Math.min(failures, 4);
}
