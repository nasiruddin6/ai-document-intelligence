"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { DocumentItem, listDocuments } from "@/lib/api";
import { EmptyState, ErrorState, Loading, StatusBadge } from "@/components/ui";

export default function DocumentsPage() {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [fileType, setFileType] = useState("");
  const [items, setItems] = useState<DocumentItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams({ page: "1", page_size: "50", sort: "-uploaded_at" });
    if (q) params.set("q", q);
    if (status) params.set("status", status);
    if (fileType) params.set("file_type", fileType);
    const handle = window.setTimeout(() => {
      listDocuments(params)
        .then((page) => {
          setItems(page.items);
          setError(null);
        })
        .catch((reason: Error) => {
          setItems([]);
          setError(reason.message);
        });
    }, 250);
    return () => window.clearTimeout(handle);
  }, [q, status, fileType]);

  return (
    <section className="space-y-4">
      <form className="grid gap-3 rounded-xl bg-white p-4 shadow-sm md:grid-cols-3" onSubmit={(event) => event.preventDefault()}>
        <label className="text-sm">
          Search name
          <input className="mt-1 w-full rounded border px-3 py-2" value={q} onChange={(event) => setQ(event.target.value)} />
        </label>
        <label className="text-sm">
          Status
          <select className="mt-1 w-full rounded border px-3 py-2" value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value="">Any</option>
            {["uploaded", "queued", "processing", "extracted", "review_required", "completed", "failed"].map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          File type
          <select className="mt-1 w-full rounded border px-3 py-2" value={fileType} onChange={(event) => setFileType(event.target.value)}>
            <option value="">Any</option>
            {["pdf", "jpg", "png", "tiff", "xlsx", "xls", "csv"].map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
      </form>
      {error ? <ErrorState message={error} /> : null}
      {!items ? <Loading label="Loading documents" /> : null}
      {items && items.length === 0 ? <EmptyState title="No documents" body="Upload a file or change the filters." /> : null}
      {items && items.length > 0 ? (
        <div className="overflow-x-auto rounded-xl bg-white shadow-sm">
          <table className="min-w-full text-left text-sm">
            <thead className="border-b text-slate-500">
              <tr>
                <th className="px-4 py-3">Name</th>
                <th className="px-4 py-3">Type</th>
                <th className="px-4 py-3">Uploaded</th>
                <th className="px-4 py-3">Status</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id} className="border-b last:border-0">
                  <td className="px-4 py-3">
                    <Link className="font-medium text-brand" href={`/documents/${item.id}`}>
                      {item.original_filename}
                    </Link>
                  </td>
                  <td className="px-4 py-3 uppercase">{item.file_type}</td>
                  <td className="px-4 py-3">{new Date(item.uploaded_at).toLocaleString()}</td>
                  <td className="px-4 py-3">
                    <StatusBadge status={item.processing_status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
