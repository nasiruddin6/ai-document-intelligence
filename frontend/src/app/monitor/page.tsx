"use client";

import { useEffect, useState } from "react";
import { api, DocumentItem, listDocuments } from "@/lib/api";
import { EmptyState, ErrorState, Loading, StatusBadge, useToast } from "@/components/ui";

export default function MonitorPage() {
  const toast = useToast();
  const [items, setItems] = useState<DocumentItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  function load() {
    Promise.all([
      listDocuments(new URLSearchParams({ status: "processing", page_size: "50" })),
      listDocuments(new URLSearchParams({ status: "queued", page_size: "50" })),
      listDocuments(new URLSearchParams({ status: "failed", page_size: "50" })),
    ])
      .then(([processing, queued, failed]) => setItems([...processing.items, ...queued.items, ...failed.items]))
      .catch((reason: Error) => setError(reason.message));
  }

  useEffect(load, []);

  async function reprocess(id: string) {
    try {
      const accepted = await api<{ queued: boolean }>(`/documents/${id}/reprocess`, { method: "POST", body: "{}" });
      toast.push(accepted.queued ? "Reprocess queued." : "Document was not queued.");
      load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Reprocess failed.");
    }
  }

  if (error) return <ErrorState message={error} />;
  if (!items) return <Loading label="Loading jobs" />;
  if (!items.length) return <EmptyState title="No active or failed jobs" body="Processing and failed documents will show up here." />;

  return (
    <ul className="space-y-2">
      {items.map((item) => (
        <li key={item.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-white px-4 py-3 shadow-sm">
          <div>
            <p className="font-medium">{item.original_filename}</p>
            <p className="text-xs text-slate-500">{item.last_error_code ?? "No error code"}</p>
          </div>
          <div className="flex items-center gap-3">
            <StatusBadge status={item.processing_status} />
            <button className="rounded border px-3 py-1 text-sm" type="button" onClick={() => void reprocess(item.id)}>
              Reprocess
            </button>
          </div>
        </li>
      ))}
    </ul>
  );
}
