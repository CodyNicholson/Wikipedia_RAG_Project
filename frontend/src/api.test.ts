import { describe, expect, it } from "vitest";
import { parseEvent } from "./api";

describe("parseEvent", () => {
  it("reads an SSE block", () => {
    expect(parseEvent('event: token\ndata: {"text": "Hi"}')).toEqual({ type: "token", text: "Hi" });
  });
  it("ignores blocks without an event name", () => {
    expect(parseEvent('data: {"text": "Hi"}')).toBeNull();
  });
});
