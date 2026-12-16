export interface ErrorDetail {
  code: string
  message: string
}

export interface ErrorEnvelope {
  error: ErrorDetail
}

export interface InvoiceBrief {
  invoice_number: string | null
  invoice_date: string | null
  supplier_name: string | null
  customer_name: string | null
  total: string | null
  currency: string | null
}

export interface IssueCounts {
  error: number
  warning: number
  info: number
}

export interface DocumentSummary {
  id: string
  original_filename: string
  file_type: string
  size_bytes: number
  status: string
  review_state: string
  error_code: string | null
  error_message: string | null
  page_count: number | null
  attempts: number
  created_at: string
  processed_at: string | null
  invoice: InvoiceBrief | null
  issue_counts: IssueCounts
}

export interface DocumentList {
  items: DocumentSummary[]
  total: number
  limit: number
  offset: number
}

export interface SearchResultItem {
  document: DocumentSummary
  score: number
  matched_by: string[]
  keyword_score: number | null
  similarity: number | null
  snippet: string | null
}

export interface SearchResponse {
  query: string
  mode: string
  items: SearchResultItem[]
  warnings: string[]
}

export interface UploadItemResult {
  filename: string
  id: string | null
  status: string | null
  error: ErrorDetail | null
  same_content_as: string[]
}

export interface UploadResponse {
  items: UploadItemResult[]
}

export interface DocumentStatus {
  status: string
  review_state: string
  progress_stage: string | null
  progress_current: number
  progress_total: number
  error_code: string | null
  error_message: string | null
  attempts: number
  updated_at: string
}

export type Certainty = 'high' | 'medium' | 'low'

export interface FieldMeta {
  raw: string | null
  certainty: Certainty | null
  evidence: string | null
  grounded: boolean | null
  issues: string[]
}

export interface ExtractionLineItem {
  description: string | null
  quantity: string | null
  unit_price: string | null
  amount: string | null
  raw: Record<string, string | null>
}

export interface InvoiceExtraction {
  invoice_number: string | null
  invoice_date: string | null
  supplier_name: string | null
  customer_name: string | null
  subtotal: string | null
  tax: string | null
  total: string | null
  currency: string | null
  line_items: ExtractionLineItem[]
  field_meta: Record<string, FieldMeta>
  warnings: string[]
  model_name: string | null
  prompt_version: string | null
}

export interface ExtractionOut {
  id: string
  version: number
  source: string
  is_current: boolean
  created_at: string
  model_name: string | null
  prompt_version: string | null
  llm_calls: number
  input_tokens: number | null
  output_tokens: number | null
  result: InvoiceExtraction | null
}

export interface IssueOut {
  id: string
  code: string
  severity: string
  field: string | null
  message: string
  details: Record<string, string>
  created_at: string
}

export interface DocumentDetail extends DocumentSummary {
  progress_stage: string | null
  progress_current: number
  progress_total: number
  extraction: ExtractionOut | null
  issues: IssueOut[]
}

export interface PageOut {
  page_number: number
  source: string
  ocr_confidence: number | null
  warnings: string[]
  text: string
}

export interface EventOut {
  id: string
  event_type: string
  message: string | null
  details: Record<string, string>
  created_at: string
}

export interface ExtractionVersionOut {
  id: string
  version: number
  source: string
  is_current: boolean
  created_at: string
  model_name: string | null
  prompt_version: string | null
  llm_calls: number
  input_tokens: number | null
  output_tokens: number | null
}

export interface StatsResponse {
  total_documents: number
  by_status: Record<string, number>
  by_review_state: Record<string, number>
  failed_by_error_code: Record<string, number>
  average_processing_seconds: number | null
  maximum_processing_seconds: number | null
  total_llm_calls: number
  total_input_tokens: number
  total_output_tokens: number
}

export type CorrectionValue = string | number | null

export interface CorrectionFields {
  invoice_number?: string | null
  invoice_date?: string | null
  supplier_name?: string | null
  customer_name?: string | null
  subtotal?: CorrectionValue
  tax?: CorrectionValue
  total?: CorrectionValue
  currency?: string | null
}

export interface CorrectionLineItem {
  description?: string | null
  quantity?: CorrectionValue
  unit_price?: CorrectionValue
  amount?: CorrectionValue
}

export interface CorrectDocumentFieldsRequest {
  expected_version: number
  fields?: CorrectionFields
  line_items?: CorrectionLineItem[]
  note?: string | null
  mark_reviewed?: boolean
}

export interface ReprocessResponse {
  document_id: string
  job_id: string
  status: string
}

export interface DocumentListParams {
  status?: string
  review_state?: string
  q?: string
  supplier?: string
  invoice_number?: string
  currency?: string
  date_from?: string
  date_to?: string
  min_total?: string | number
  max_total?: string | number
  issue_code?: string
  sort?:
    | 'created_at'
    | 'invoice_date'
    | 'total'
    | 'supplier_name'
    | 'original_filename'
  order?: 'asc' | 'desc'
  limit?: number
  offset?: number
}

export interface SearchParams {
  q: string
  mode?: 'hybrid' | 'keyword' | 'semantic'
  status?: string
  review_state?: string
  supplier?: string
  invoice_number?: string
  currency?: string
  date_from?: string
  date_to?: string
  min_total?: string | number
  max_total?: string | number
  issue_code?: string
  limit?: number
}
