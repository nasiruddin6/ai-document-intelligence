export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api/v1";

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export function parseErrorPayload(status: number, body: unknown): ApiError {
  const record = body as { error?: { code?: string; message?: string }; detail?: unknown };
  const message =
    record?.error?.message ??
    (typeof record?.detail === "string" ? record.detail : "The request failed.");
  return new ApiError(status, record?.error?.code ?? "request_failed", message);
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...init?.headers,
    },
  });
  const text = await response.text();
  const body = text ? JSON.parse(text) : null;
  if (!response.ok && response.status !== 207) {
    throw parseErrorPayload(response.status, body);
  }
  return body as T;
}

export type DocumentItem = {
  id: string;
  original_filename: string;
  file_type: string;
  mime_type: string;
  file_size: number;
  file_hash: string;
  processing_status: string;
  uploaded_at: string;
  processed_at: string | null;
  updated_at: string;
  processing_attempts: number;
  last_error_code: string | null;
  last_error_retryable: boolean | null;
  page_count?: number | null;
  file_metadata?: Record<string, unknown> | null;
  processing_history?: {
    id: string;
    operation: string;
    status: string;
    started_at: string;
    completed_at: string | null;
    error_message: string | null;
  }[];
};

export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type Invoice = {
  id: string;
  document_id: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  subtotal: string | null;
  tax: string | null;
  total: string | null;
  currency: string | null;
  confidence_score: string | null;
  review_required: boolean;
  line_items: {
    id: string;
    line_number: number;
    description: string | null;
    quantity: string | null;
    unit_price: string | null;
    tax: string | null;
    line_total: string | null;
  }[];
  validation_errors: {
    id: string;
    field_name: string;
    error_type: string;
    message: string;
    severity: string;
    resolved: boolean;
  }[];
};

export type Content = {
  document_id: string;
  text: string;
  segments: { method: string; page_kind: string; text: string; ocr_confidence: number | null }[];
};

export type SearchPage = Page<{
  document_id: string;
  filename: string;
  file_type: string;
  processing_status: string;
  invoice_number: string | null;
  supplier_name: string | null;
  snippet: string | null;
  score: number | null;
}> & { mode: string; semantic_available: boolean };

export type Comparison = {
  comparison_id: string;
  verification_status: string;
  review_required: boolean;
  reason: string | null;
  matched_fields: { field: string; source_value: unknown; compared_value: unknown }[];
  mismatched_fields: { field: string; source_value: unknown; compared_value: unknown; reason: string | null }[];
  missing_fields: { field: string; source_value: unknown; compared_value: unknown }[];
};

export function listDocuments(params: URLSearchParams) {
  const query = params.toString();
  return api<Page<DocumentItem>>(`/documents${query ? `?${query}` : ""}`);
}

export function countDocuments(status?: string) {
  const params = new URLSearchParams({ page: "1", page_size: "1" });
  if (status) params.set("status", status);
  return listDocuments(params).then((page) => page.total);
}

export const ACCEPTED_EXTENSIONS = ["pdf", "jpg", "jpeg", "png", "tif", "tiff", "xlsx", "xls", "csv"];

export function invalidFiles(files: File[]) {
  return files.filter((file) => {
    const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
    return !ACCEPTED_EXTENSIONS.includes(ext);
  });
}
