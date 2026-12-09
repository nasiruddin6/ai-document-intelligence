"use client";

import { FormEvent, useEffect, useState } from "react";
import { api, Comparison, DocumentItem, listDocuments } from "@/lib/api";
import { EmptyState, ErrorState, Loading, useToast } from "@/components/ui";

export default function VerificationPage() {
  const toast = useToast();
  const [docs, setDocs] = useState<DocumentItem[] | null>(null);
  const [source, setSource] = useState("");
  const [compared, setCompared] = useState("");
  const [result, setResult] = useState<Comparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    listDocuments(new URLSearchParams({ page_size: "100" }))
      .then((page) => setDocs(page.items))
      .catch((reason: Error) => setError(reason.message));
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!source || !compared || source === compared) {
      setError("Select two different documents.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const comparison = await api<Comparison>("/comparisons", {
        method: "POST",
        body: JSON.stringify({ source_document_id: source, compared_document_id: compared }),
      });
      setResult(comparison);
      toast.push(`Verification ${comparison.verification_status.replaceAll("_", " ")}.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Verification failed.");
    } finally {
      setBusy(false);
    }
  }

  if (!docs && !error) return <Loading label="Loading documents" />;

  return (
    <section className="space-y-4">
      <form className="grid gap-3 rounded-xl bg-white p-4 shadow-sm md:grid-cols-3" onSubmit={submit}>
        <select aria-label="Source document" className="rounded border px-3 py-2" value={source} onChange={(event) => setSource(event.target.value)} required>
          <option value="">Source</option>
          {docs?.map((item) => (
            <option key={item.id} value={item.id}>
              {item.original_filename}
            </option>
          ))}
        </select>
        <select aria-label="Compared document" className="rounded border px-3 py-2" value={compared} onChange={(event) => setCompared(event.target.value)} required>
          <option value="">Compared</option>
          {docs?.map((item) => (
            <option key={item.id} value={item.id}>
              {item.original_filename}
            </option>
          ))}
        </select>
        <button className="rounded-md bg-brand px-4 py-2 text-sm text-white disabled:opacity-60" disabled={busy}>
          Compare
        </button>
      </form>
      {error ? <ErrorState message={error} /> : null}
      {result ? (
        <div className="space-y-4">
          <p className="rounded-lg bg-white px-4 py-3 text-sm shadow-sm">
            Status: {result.verification_status}
            {result.reason ? ` — ${result.reason}` : ""}
          </p>
          <FieldList title="Matching fields" rows={result.matched_fields} />
          <FieldList title="Mismatched fields" rows={result.mismatched_fields} />
          {!result.matched_fields.length && !result.mismatched_fields.length ? (
            <EmptyState title="No field comparison" body={result.reason ?? "The documents could not be compared."} />
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function FieldList({
  title,
  rows,
}: {
  title: string;
  rows: { field: string; source_value: unknown; compared_value: unknown; reason?: string | null }[];
}) {
  if (!rows.length) return null;
  return (
    <article className="rounded-xl bg-white p-4 shadow-sm">
      <h3 className="font-medium">{title}</h3>
      <ul className="mt-2 space-y-2 text-sm">
        {rows.map((row) => (
          <li key={row.field}>
            <span className="font-medium">{row.field}</span>: {String(row.source_value ?? "—")} vs {String(row.compared_value ?? "—")}
            {row.reason ? <span className="text-slate-500"> ({row.reason})</span> : null}
          </li>
        ))}
      </ul>
    </article>
  );
}
