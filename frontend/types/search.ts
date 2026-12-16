/**
 * AgentDesk Owner Global Search Types (Phase 17 Stage 3).
 */

export type SearchEntityType =
  | "conversation"
  | "lead"
  | "appointment"
  | "knowledge";

export interface GlobalSearchParams {
  q: string;
  limit?: number;
}

export interface GlobalSearchResultItem {
  entity_type: SearchEntityType;
  id: string;
  title: string;
  subtitle: string | null;
  badge: string | null;
  href: string;
  timestamp: string | null;
}

export interface GlobalSearchResponse {
  query: string;
  limit: number;
  total: number;
  conversations: GlobalSearchResultItem[];
  leads: GlobalSearchResultItem[];
  appointments: GlobalSearchResultItem[];
  knowledge: GlobalSearchResultItem[];
}
