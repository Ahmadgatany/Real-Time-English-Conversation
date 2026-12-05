import { describe, expect, it } from "vitest";
import { resolveServiceUrls } from "./service-urls";

describe("service URL configuration", () => {
  it("keeps local development defaults outside production", () => {
    expect(resolveServiceUrls({ production: false })).toEqual({
      apiBase: "http://localhost:8000",
      websocketBase: "ws://localhost:8000/ws/conversation",
    });
  });

  it("requires explicit secure URLs in production", () => {
    expect(() => resolveServiceUrls({ production: true })).toThrow("requires NEXT_PUBLIC_API_URL");
    expect(() => resolveServiceUrls({
      production: true,
      apiUrl: "http://localhost:8000",
      websocketUrl: "ws://localhost:8000/ws/conversation",
    })).toThrow("must use HTTPS and WSS");
    expect(resolveServiceUrls({
      production: true,
      apiUrl: "https://api.example.com",
      websocketUrl: "wss://api.example.com/ws/conversation",
    })).toEqual({
      apiBase: "https://api.example.com",
      websocketBase: "wss://api.example.com/ws/conversation",
    });
  });
});
