import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { uploadDocuments } from '../api/client'
import type { UploadItemResult } from '../api/types'
import { StatusBadge } from '../components/StatusBadge'
import { useStatusPolling } from '../hooks/useStatusPolling'

const MAX_FILES = 20
const ACCEPTED_EXTENSIONS = new Set([
  'pdf',
  'jpg',
  'jpeg',
  'png',
  'tif',
  'tiff',
  'xlsx',
  'xls',
  'csv',
])
const FILE_PICKER_ACCEPT =
  '.pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv'

type UploadResult = UploadItemResult

function extensionOf(filename: string): string {
  return filename.split('.').pop()?.toLowerCase() ?? ''
}

function UploadResultRow({ result }: { result: UploadResult }) {
  const { status, error } = useStatusPolling(result.id)
  const rejected = !result.id

  return (
    <li className="rounded-card border border-line bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="font-medium text-ink">{result.filename}</p>
          {rejected ? (
            <p className="mt-1 text-sm text-danger">
              Rejected: {result.error?.message ?? 'The file was rejected.'}
            </p>
          ) : (
            <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
              <Link
                className="text-sm font-medium text-accent underline underline-offset-2"
                to={`/documents/${result.id}`}
              >
                Open document
              </Link>
              {result.same_content_as.length > 0 && (
                <span className="text-sm text-muted">
                  This content was uploaded before.{' '}
                  <Link
                    className="font-medium text-accent underline underline-offset-2"
                    to={`/documents/${result.same_content_as[0]}`}
                  >
                    View first match
                  </Link>
                </span>
              )}
            </div>
          )}
        </div>
        {!rejected && (
          <StatusBadge
            kind="status"
            value={status?.status ?? result.status ?? 'queued'}
          />
        )}
      </div>
      {!rejected &&
        status &&
        (status.progress_stage || status.progress_total > 0) && (
          <div className="mt-3 text-sm text-muted" aria-live="polite">
            <p>
              {status.progress_stage ?? 'Processing'}
              {status.progress_total > 0
                ? ` (${status.progress_current}/${status.progress_total})`
                : ''}
            </p>
            {status.progress_total > 0 && (
              <progress
                aria-label="Processing progress"
                className="mt-2 h-2 w-full accent-accent"
                max={status.progress_total}
                value={Math.min(status.progress_current, status.progress_total)}
              />
            )}
          </div>
        )}
      {!rejected && error && (
        <p className="mt-2 text-sm text-warning" role="status">
          {error}
        </p>
      )}
    </li>
  )
}

export function UploadPage() {
  const inputRef = useRef<HTMLInputElement>(null)
  const [files, setFiles] = useState<File[]>([])
  const [results, setResults] = useState<UploadResult[]>([])
  const [message, setMessage] = useState('')
  const [requestError, setRequestError] = useState('')
  const [uploading, setUploading] = useState(false)

  function addFiles(fileList: FileList | File[]) {
    if (uploading) return

    const incoming = Array.from(fileList)
    const unsupported = incoming.filter(
      (file) => !ACCEPTED_EXTENSIONS.has(extensionOf(file.name)),
    )
    const accepted = incoming.filter((file) =>
      ACCEPTED_EXTENSIONS.has(extensionOf(file.name)),
    )

    if (files.length + accepted.length > MAX_FILES) {
      setMessage(`You can select a maximum of ${MAX_FILES} files per upload.`)
      return
    }

    setFiles((current) => [...current, ...accepted])
    if (unsupported.length > 0) {
      setMessage(
        `Unsupported file type: ${unsupported.map((file) => file.name).join(', ')}.`,
      )
    } else {
      setMessage('')
    }
  }

  function removeFile(index: number) {
    setFiles((current) => current.filter((_, fileIndex) => fileIndex !== index))
    setMessage('')
  }

  async function submitUpload() {
    if (files.length === 0 || uploading) return
    setUploading(true)
    setRequestError('')
    try {
      const response = await uploadDocuments(files)
      setResults(response.items)
      setFiles([])
      setMessage('')
    } catch (caught: unknown) {
      setRequestError(
        caught instanceof Error ? caught.message : 'The upload failed.',
      )
    } finally {
      setUploading(false)
    }
  }

  return (
    <section className="space-y-6">
      <div>
        <h1 className="mt-2 text-3xl font-semibold tracking-tight text-ink">
          Upload documents
        </h1>
      </div>

      <div
        className="rounded-card border-2 border-dashed border-line bg-surface p-8 text-center"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault()
          addFiles(event.dataTransfer.files)
        }}
      >
        <p className="font-medium text-ink">Drop files here to add them</p>
        <p className="mt-2 text-sm text-muted">
          PDF, JPG, JPEG, PNG, TIF, TIFF, XLSX, XLS, or CSV · Up to 20 files
        </p>
        <input
          ref={inputRef}
          accept={FILE_PICKER_ACCEPT}
          className="sr-only"
          multiple
          onChange={(event) => {
            if (event.currentTarget.files) addFiles(event.currentTarget.files)
            event.currentTarget.value = ''
          }}
          type="file"
        />
        <button
          className="mt-5 rounded-control bg-accent px-4 py-2 text-sm font-medium text-accent-foreground hover:opacity-90"
          onClick={() => inputRef.current?.click()}
          type="button"
        >
          Choose files
        </button>
      </div>

      {message && (
        <p className="text-sm text-warning" role="status">
          {message}
        </p>
      )}

      {files.length > 0 && (
        <section aria-label="Selected files" className="space-y-3">
          <h2 className="text-lg font-semibold text-ink">
            Selected files ({files.length})
          </h2>
          <ul className="divide-y divide-line rounded-card border border-line bg-surface">
            {files.map((file, index) => (
              <li
                className="flex items-center justify-between gap-4 p-4"
                key={`${file.name}-${index}`}
              >
                <span className="break-all text-sm text-ink">{file.name}</span>
                <button
                  aria-label={`Remove ${file.name}`}
                  className="shrink-0 rounded-control px-3 py-1 text-sm font-medium text-danger hover:bg-soft"
                  disabled={uploading}
                  onClick={() => removeFile(index)}
                  type="button"
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
          <button
            className="rounded-control bg-accent px-5 py-2.5 text-sm font-semibold text-accent-foreground disabled:cursor-not-allowed disabled:opacity-50"
            disabled={uploading}
            onClick={() => void submitUpload()}
            type="button"
          >
            {uploading
              ? 'Uploading…'
              : `Upload ${files.length} ${files.length === 1 ? 'file' : 'files'}`}
          </button>
        </section>
      )}

      {requestError && (
        <p className="text-sm text-danger" role="alert">
          {requestError}
        </p>
      )}

      {results.length > 0 && (
        <section aria-label="Upload results" className="space-y-3">
          <h2 className="text-lg font-semibold text-ink">Upload results</h2>
          <ul className="space-y-3">
            {results.map((result, index) => (
              <UploadResultRow
                key={result.id ?? `${result.filename}-${index}`}
                result={result}
              />
            ))}
          </ul>
          <Link
            className="inline-flex text-sm font-medium text-accent underline underline-offset-2"
            to="/documents"
          >
            View all documents
          </Link>
        </section>
      )}
    </section>
  )
}
