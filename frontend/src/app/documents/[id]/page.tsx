"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, Content, DocumentItem, Invoice } from "@/lib/api";
import { ErrorState, Loading, StatusBadge } from "@/components/ui";

export default function DocumentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [doc, setDoc] = useState<DocumentItem | null>(null);
  const [content, setContent] = useState<Content | null>(null);
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([
      api<DocumentItem>(`/documents/${id}`),
      api<Content>(`/documents/${id}/content`),
      api<Invoice[]>(`/documents/${id}/invoices`),
    ])
      .then(([document, extracted, stored]) => {
        setDoc(document);
        setContent(extracted);
        setInvoices(stored);
      })
      .catch((reason: Error) => setError(reason.message));
  }, [id]);

  if (error) return <ErrorState message={error} />;
  if (!doc || !content || !invoices) return <Loading label="Loading document" />;

  return (
    <section className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-semibold">{doc.original_filename}</h2>
          <p className="text-sm text-slate-500">
            {doc.file_type} · {doc.file_size} bytes · {doc.page_count ?? "—"} pages
          </p>
        </div>
        <div className="flex items-center gap-3">
          <StatusBadge status={doc.processing_status} />
          <Link className="rounded-md bg-brand px-3 py-2 text-sm text-white" href={`/documents/${id}/review`}>
            Review
          </Link>
        </div>
      </div>
      <article className="rounded-xl bg-white p-5 shadow-sm">
        <h3 className="font-medium">Extracted text</h3>
        {content.text ? (
          <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap text-sm">{content.text}</pre>
        ) : (
          <p className="mt-2 text-sm text-slate-500">No extracted text is stored yet.</p>
        )}
        {content.segments.some((segment) => segment.ocr_confidence != null) ? (
          <ul className="mt-3 text-sm text-slate-600">
            {content.segments.map((segment, index) => (
              <li key={index}>
                {segment.method}: confidence {segment.ocr_confidence ?? "n/a"}
              </li>
            ))}
          </ul>
        ) : null}
      </article>
      {invoices.length === 0 ? <p className="text-sm text-slate-500">No invoice has been extracted for this document.</p> : null}
      {invoices.map((invoice) => (
        <article key={invoice.id} className="rounded-xl bg-white p-5 shadow-sm">
          <h3 className="font-medium">Invoice {invoice.invoice_number ?? "without a number"}</h3>
          <p className="text-sm text-slate-500">Confidence {invoice.confidence_score ?? "not scored"}</p>
          <dl className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
            <div>Supplier: {invoice.supplier_name ?? "—"}</div>
            <div>Customer: {invoice.customer_name ?? "—"}</div>
            <div>Date: {invoice.invoice_date ?? "—"}</div>
            <div>
              Total: {invoice.total ?? "—"} {invoice.currency ?? ""}
            </div>
          </dl>
          <table className="mt-4 w-full text-left text-sm">
            <thead>
              <tr className="text-slate-500">
                <th>#</th>
                <th>Description</th>
                <th>Qty</th>
                <th>Price</th>
                <th>Total</th>
              </tr>
            </thead>
            <tbody>
              {invoice.line_items.map((line) => (
                <tr key={line.id}>
                  <td>{line.line_number}</td>
                  <td>{line.description ?? "—"}</td>
                  <td>{line.quantity ?? "—"}</td>
                  <td>{line.unit_price ?? "—"}</td>
                  <td>{line.line_total ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {invoice.validation_errors.length ? (
            <ul className="mt-4 space-y-1 text-sm text-rose-700">
              {invoice.validation_errors.map((item) => (
                <li key={item.id}>
                  {item.severity}: {item.message} {item.resolved ? "(resolved)" : ""}
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-3 text-sm text-emerald-700">No open validation errors on this invoice.</p>
          )}
        </article>
      ))}
    </section>
  );
}
