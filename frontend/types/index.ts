/**
 * AgentDesk Core Types Foundation.
 */

export * from "./api";
export * from "./business";
export * from "./chat";
export * from "./agents";
export * from "./knowledge";
export * from "./leads";
export * from "./appointments";
export * from "./google-calendar";
export * from "./voice";
export * from "./whatsapp";
export * from "./conversations";
export * from "./dashboard";
export * from "./analytics";

export interface SystemHealth {
  status: "healthy" | "unhealthy" | "degraded";
  app: string;
  version: string;
  environment: string;
  timestamp: string;
  database?: {
    status: string;
    pgvector?: string;
    error?: string;
  };
  redis?: {
    status: string;
    error?: string;
  };
}
