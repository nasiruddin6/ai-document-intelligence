"use client";

import { useState } from "react";
import { API_URL, invalidFiles } from "@/lib/api";
import { ErrorState, useToast } from "@/components/ui";

type Result = {
  filename: string;
  status: string;
  document_id: string | null;
  error: { message: string } | null;
};

export default function UploadPage() {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<Result[] | null>(null);

  async function send(files: File[]) {
    const rejected = invalidFiles(files);
    if (rejected.length) {
      setError(`Unsupported format: ${rejected.map((file) => file.name).join(", ")}`);
      return;
    }
    if (files.length > 10) {
      setError("At most 10 files can be uploaded at once.");
      return;
    }
    setError(null);
    setBusy(true);
    setProgress(10);
    const body = new FormData();
    files.forEach((file) => body.append("files", file));
    try {
      const response = await fetch(`${API_URL}/documents/upload`, { method: "POST", body });
      setProgress(100);
      const payload = await response.json();
      if (!response.ok && response.status !== 207 && response.status !== 422) {
        throw new Error(payload?.error?.message ?? "Upload failed.");
      }
      setResults(payload.results);
      toast.push(`Received ${payload.summary.received} file(s).`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Upload failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mx-auto max-w-3xl space-y-4">
      <div
        className="rounded-xl border-2 border-dashed border-slate-300 bg-white px-6 py-16 text-center"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault();
          void send(Array.from(event.dataTransfer.files));
        }}
      >
        <p className="font-medium">Drop PDF, image or spreadsheet files</p>
        <p className="mt-1 text-sm text-slate-500">pdf, jpg, png, tiff, xlsx, xls, csv</p>
        <label className="mt-4 inline-block cursor-pointer rounded-md bg-brand px-4 py-2 text-sm text-white">
          Choose files
          <input
            className="sr-only"
            type="file"
            multiple
            aria-label="Choose documents"
            onChange={(event) => {
              if (event.target.files) void send(Array.from(event.target.files));
            }}
          />
        </label>
      </div>
      {busy ? (
        <div>
          <div className="h-2 overflow-hidden rounded bg-slate-200" aria-valuenow={progress} aria-valuemin={0} aria-valuemax={100} role="progressbar">
            <div className="h-full bg-brand" style={{ width: `${progress}%` }} />
          </div>
        </div>
      ) : null}
      {error ? <ErrorState message={error} /> : null}
      {results ? (
        <ul className="space-y-2">
          {results.map((item) => (
            <li key={`${item.filename}-${item.document_id}`} className="rounded-lg bg-white px-4 py-3 text-sm shadow-sm">
              <span className="font-medium">{item.filename}</span>
              <span className="ml-2 uppercase text-slate-500">{item.status}</span>
              {item.error ? <p className="text-rose-700">{item.error.message}</p> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
