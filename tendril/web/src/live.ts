import type { QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import type { Event } from "./api";
import { isTaskId, keys } from "./queries";

export type LiveState = "connecting" | "live" | "reconnecting";

let state: LiveState = "connecting";
const listeners = new Set<() => void>();

function setState(next: LiveState) {
  state = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useLiveState(): LiveState {
  return useSyncExternalStore(subscribe, () => state);
}

const RETRY_MS = 3000;

/**
 * Opens the app's one EventSource and refetches whatever each event touches.
 * The browser retries a dropped stream by itself and sends Last-Event-ID, so
 * the server replays what was missed. It gives up only when the server
 * answers with an error, and then this opens a new stream.
 */
export function startLiveFeed(client: QueryClient) {
  const connect = () => {
    const source = new EventSource("/api/stream");
    source.onopen = () => {
      setState("live");
      // Data fetched before the stream opened may predate its first event.
      void client.invalidateQueries();
    };
    source.onmessage = (message: MessageEvent<string>) => {
      const event = JSON.parse(message.data) as Event;
      void client.invalidateQueries({ queryKey: keys.inbox });
      // A goal page shows its tasks' states, and a task event names only the task.
      void client.invalidateQueries({ queryKey: keys.goals });
      if (isTaskId(event.item)) {
        void client.invalidateQueries({ queryKey: keys.task(event.item) });
      }
    };
    source.onerror = () => {
      setState("reconnecting");
      if (source.readyState === EventSource.CLOSED) {
        window.setTimeout(connect, RETRY_MS);
      }
    };
  };
  connect();
}
