import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { onReturn, setCallActive, shouldRest, UNATTENDED_MS, watchActivity } from "./rest";

describe("letting a free host sleep", () => {
  beforeEach(() => { vi.useFakeTimers(); watchActivity(); setCallActive(false); });
  afterEach(() => { setCallActive(false); vi.useRealTimers(); });

  it("never hangs up while the server is not resting", () => {
    vi.advanceTimersByTime(UNATTENDED_MS * 10);
    expect(shouldRest(false)).toBe(false);
  });

  it("hangs up a tab nobody has touched, but not one in use", () => {
    window.dispatchEvent(new Event("pointerdown"));
    expect(shouldRest(true)).toBe(false);
    vi.advanceTimersByTime(UNATTENDED_MS);
    expect(shouldRest(true)).toBe(true);
    window.dispatchEvent(new Event("keydown"));
    expect(shouldRest(true)).toBe(false);
  });

  it("never hangs up on a call", () => {
    setCallActive(true);
    vi.advanceTimersByTime(UNATTENDED_MS * 10);
    expect(shouldRest(true)).toBe(false);
  });

  it("comes back once, on the first sign of a person", () => {
    const fn = vi.fn();
    onReturn(fn);
    window.dispatchEvent(new Event("pointerdown"));
    window.dispatchEvent(new Event("keydown"));
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("can be called off", () => {
    const fn = vi.fn();
    onReturn(fn)();
    window.dispatchEvent(new Event("pointerdown"));
    expect(fn).not.toHaveBeenCalled();
  });
});
