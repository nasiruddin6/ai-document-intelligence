"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";
import { api, type SearchPage as SearchResult } from "@/lib/api";
import { EmptyState, ErrorState, StatusBadge, useToast } from "@/components/ui";

export default function SearchPage() {
  const toast = useToast();
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<"keyword" | "semantic">("keyword");
  const [status, setStatus] = useState("");
  const [currency, setCurrency] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!q.trim()) {
      setError("Enter a search query.");
      return;
    }
    setError(null);
    const params = new URLSearchParams({ q: q.trim() });
    if (status) params.set("processing_status", status);
    if (currency) params.set("currency", currency.toUpperCase());
    try {
      const page =
        mode === "semantic"
          ? await api<SearchResult>(`/search/semantic?${params}`)
          : await api<SearchResult>(`/search?${params}&mode=keyword`);
      setResult(page);
      if (mode === "semantic" && !page.semantic_available) {
        toast.push("Semantic search did not run.");
      }
    } catch (reason) {
      setResult(null);
      setError(reason instanceof Error ? reason.message : "Search failed.");
    }
  }

  return (
    <section className="space-y-4">
      <form className="grid gap-3 rounded-xl bg-white p-4 shadow-sm md:grid-cols-4" onSubmit={submit}>
        <input aria-label="Query" className="rounded border px-3 py-2 md:col-span-2" value={q} onChange={(event) => setQ(event.target.value)} required />
        <select aria-label="Search mode" className="rounded border px-3 py-2" value={mode} onChange={(event) => setMode(event.target.value as "keyword" | "semantic")}>
          <option value="keyword">Keyword</option>
          <option value="semantic">Semantic</option>
        </select>
        <button className="rounded-md bg-brand px-4 py-2 text-sm text-white">Search</button>
        <select aria-label="Status filter" className="rounded border px-3 py-2" value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">Any status</option>
          <option value="completed">completed</option>
          <option value="review_required">review required</option>
          <option value="failed">failed</option>
        </select>
        <input aria-label="Currency" className="rounded border px-3 py-2" placeholder="USD" maxLength={3} value={currency} onChange={(event) => setCurrency(event.target.value)} />
      </form>
      {error ? <ErrorState message={error} /> : null}
      {result && result.items.length === 0 ? <EmptyState title="No matches" body="Try another query or clear a filter." /> : null}
      {result?.items.map((item) => (
        <article key={item.document_id} className="rounded-xl bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between gap-3">
            <Link className="font-medium text-brand" href={`/documents/${item.document_id}`}>
              {item.filename}
            </Link>
            <StatusBadge status={item.processing_status} />
          </div>
          <p className="mt-1 text-sm text-slate-500">
            {item.invoice_number ?? "No invoice number"} · {item.supplier_name ?? "No supplier"} · score {item.score ?? "—"}
          </p>
          {item.snippet ? <p className="mt-2 text-sm">{item.snippet}</p> : null}
          <p className="mt-2 text-xs uppercase text-slate-400">
            {result.mode}
            {result.semantic_available ? " · embeddings used" : ""}
          </p>
        </article>
      ))}
    </section>
  );
}
