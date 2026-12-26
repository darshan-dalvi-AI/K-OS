import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useOS } from "../store";
import { UNATTENDED_MS } from "./rest";
import { connectRealtime, disconnectRealtime } from "./ws";

class FakeSocket {
  static all: FakeSocket[] = [];
  static OPEN = 1;
  OPEN = 1;
  readyState = 1;
  onopen?: () => void;
  onclose?: () => void;
  onmessage?: (e: { data: string }) => void;
  constructor() { FakeSocket.all.push(this); }
  send() {}
  close() { this.readyState = 3; this.onclose?.(); }
  pong(quiet: boolean) { this.onmessage?.({ data: JSON.stringify(quiet ? { type: "pong", quiet } : { type: "pong" }) }); }
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", FakeSocket);
  FakeSocket.all = [];
  useOS.setState({ live: true, token: "t" });
  connectRealtime();
  FakeSocket.all[0].onopen?.();
  window.dispatchEvent(new Event("pointerdown"));
});
afterEach(() => { disconnectRealtime(); vi.unstubAllGlobals(); vi.useRealTimers(); });

it("an unattended tab hangs up at night, stays away, and returns with its person", () => {
  vi.advanceTimersByTime(UNATTENDED_MS);
  FakeSocket.all[0].pong(true);
  expect(FakeSocket.all[0].readyState).toBe(3);

  vi.advanceTimersByTime(8 * 60 * 60 * 1000);      // no retry loop all night
  expect(FakeSocket.all).toHaveLength(1);

  window.dispatchEvent(new Event("pointerdown"));
  expect(FakeSocket.all).toHaveLength(2);
});

it("stays connected by day, and at night while in use", () => {
  vi.advanceTimersByTime(UNATTENDED_MS * 3);
  FakeSocket.all[0].pong(false);
  expect(FakeSocket.all[0].readyState).toBe(1);
  window.dispatchEvent(new Event("keydown"));
  FakeSocket.all[0].pong(true);
  expect(FakeSocket.all[0].readyState).toBe(1);
});

it("signing out while resting does not reconnect later", () => {
  vi.advanceTimersByTime(UNATTENDED_MS);
  FakeSocket.all[0].pong(true);
  disconnectRealtime();
  window.dispatchEvent(new Event("pointerdown"));
  expect(FakeSocket.all).toHaveLength(1);
});
