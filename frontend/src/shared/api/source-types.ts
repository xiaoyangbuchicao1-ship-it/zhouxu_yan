import type { ApiError } from "./client.ts";

export interface SourceReference {
  source_id: string;
  kind: "law" | "case" | "paper" | "web";
  title: string;
  locator?: string | null;
  section?: string | null;
  version_date?: string | null;
  version_label?: string | null;
  authors?: string | null;
  collection?: string | null;
  url?: string | null;
  domain?: string | null;
  snippet?: string | null;
  verified_read?: boolean | null;
  used_in_answer?: boolean | null;
}

export interface PaperOriginal {
  document_id: string;
  sha256: string;
  size_bytes: number;
  page?: number | null;
  page_end?: number | null;
  page_count: number;
  content_url: string;
}

export interface SourceDocument extends SourceReference {
  text: string;
  source_url?: string | null;
  notices: string[];
  original?: PaperOriginal | null;
}

export interface SourceReaderApi {
  source: (sourceId: string, signal?: AbortSignal) => Promise<SourceDocument>;
  downloadPaper: (sourceId: string, sha256?: string, signal?: AbortSignal) => Promise<Blob>;
}

export type SourceReaderError = ApiError;
