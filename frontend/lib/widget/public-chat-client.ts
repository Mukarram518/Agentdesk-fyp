import type { ChatMessageResponse } from "@/types/chat";

export interface PublicHostedSessionResponse {
  token: string;
  expires_at: string;
}

export class PublicChatHttpError extends Error {
  public readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "PublicChatHttpError";
    this.status = status;
  }
}

export async function createHostedPublicChatSession(options: {
  publicWidgetId: string;
  previousToken?: string | null;
  fetchFn?: typeof fetch;
}): Promise<PublicHostedSessionResponse> {
  const fetcher = options.fetchFn ?? fetch;
  const response = await fetcher("/api/public-chat/session", {
    method: "POST",
    cache: "no-store",
    credentials: "omit",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      public_widget_id: options.publicWidgetId,
      previous_token: options.previousToken ?? null,
    }),
  });

  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const detail =
      payload &&
      typeof payload === "object" &&
      typeof (payload as Record<string, unknown>).detail === "string"
        ? ((payload as Record<string, unknown>).detail as string)
        : "Unable to initialize chat session.";
    throw new PublicChatHttpError(detail, response.status);
  }

  if (
    !payload ||
    typeof payload !== "object" ||
    typeof (payload as Record<string, unknown>).token !== "string" ||
    typeof (payload as Record<string, unknown>).expires_at !== "string"
  ) {
    throw new PublicChatHttpError("Received unexpected chat session response.", 502);
  }

  return payload as PublicHostedSessionResponse;
}

export async function sendHostedPublicChatMessage(options: {
  apiBaseUrl: string;
  token: string;
  conversationId: string | null;
  message: string;
  requestId: string;
  fetchFn?: typeof fetch;
}): Promise<ChatMessageResponse> {
  const fetcher = options.fetchFn ?? fetch;
  const baseUrl = options.apiBaseUrl.replace(/\/+$/, "");

  const response = await fetcher(`${baseUrl}/api/v1/chat/messages`, {
    method: "POST",
    cache: "no-store",
    credentials: "omit",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      "X-Widget-Token": options.token,
    },
    body: JSON.stringify({
      conversation_id: options.conversationId,
      message: options.message,
      request_id: options.requestId,
    }),
  });

  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const detail =
      payload &&
      typeof payload === "object" &&
      typeof (payload as Record<string, unknown>).detail === "string"
        ? ((payload as Record<string, unknown>).detail as string)
        : "Unable to send your message right now. Please try again.";
    throw new PublicChatHttpError(detail, response.status);
  }

  if (
    !payload ||
    typeof payload !== "object" ||
    typeof (payload as Record<string, unknown>).conversation_id !== "string" ||
    typeof (payload as Record<string, unknown>).message !== "object"
  ) {
    throw new PublicChatHttpError("Received unexpected assistant response.", 502);
  }

  return payload as ChatMessageResponse;
}
