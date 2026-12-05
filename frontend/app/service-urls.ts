type ServiceUrlEnvironment = {
  production: boolean;
  apiUrl?: string;
  websocketUrl?: string;
};

export function resolveServiceUrls(environment: ServiceUrlEnvironment) {
  const apiUrl = environment.apiUrl?.trim();
  const websocketUrl = environment.websocketUrl?.trim();
  if (environment.production) {
    if (!apiUrl || !websocketUrl) {
      throw new Error("Production requires NEXT_PUBLIC_API_URL and NEXT_PUBLIC_WS_URL.");
    }
    try {
      if (new URL(apiUrl).protocol !== "https:" || new URL(websocketUrl).protocol !== "wss:") {
        throw new Error();
      }
    } catch {
      throw new Error("Production API and WebSocket URLs must use HTTPS and WSS.");
    }
    return { apiBase: apiUrl, websocketBase: websocketUrl };
  }
  return {
    apiBase: apiUrl || "http://localhost:8000",
    websocketBase: websocketUrl || "ws://localhost:8000/ws/conversation",
  };
}
