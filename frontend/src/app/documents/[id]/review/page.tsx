"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, Invoice } from "@/lib/api";
import { EmptyState, ErrorState, Loading, useToast } from "@/components/ui";

export default function ReviewPage() {
  const { id } = useParams<{ id: string }>();
  const toast = useToast();
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api<Invoice[]>(`/documents/${id}/invoices`)
      .then(setInvoices)
      .catch((reason: Error) => setError(reason.message));
  }, [id]);

  function updateInvoice(index: number, patch: Partial<Invoice>) {
    setInvoices((current) => current?.map((item, itemIndex) => (itemIndex === index ? { ...item, ...patch } : item)) ?? null);
  }

  async function save(invoice: Invoice) {
    setSaving(true);
    try {
      const saved = await api<Invoice>(`/documents/${id}/invoices/${invoice.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          invoice_number: invoice.invoice_number,
          invoice_date: invoice.invoice_date,
          supplier_name: invoice.supplier_name,
          customer_name: invoice.customer_name,
          subtotal: invoice.subtotal,
          tax: invoice.tax,
          total: invoice.total,
          currency: invoice.currency,
          line_items: invoice.line_items.map((line) => ({
            id: line.id,
            description: line.description || null,
            quantity: line.quantity || null,
            unit_price: line.unit_price || null,
            tax: line.tax || null,
            line_total: line.line_total || null,
          })),
        }),
      });
      setInvoices((current) => current?.map((item) => (item.id === saved.id ? saved : item)) ?? null);
      toast.push(saved.review_required ? "Saved. Validation still needs review." : "Saved. Validation passed.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  }

  if (error) return <ErrorState message={error} />;
  if (!invoices) return <Loading label="Loading invoices" />;
  if (!invoices.length) return <EmptyState title="Nothing to review" body="This document has no extracted invoice yet." />;

  return (
    <section className="space-y-6">
      {invoices.map((invoice, index) => (
        <form
          key={invoice.id}
          className="space-y-3 rounded-xl bg-white p-5 shadow-sm"
          onSubmit={(event) => {
            event.preventDefault();
            void save(invoice);
          }}
        >
          <p className="text-sm">
            Validation: {invoice.validation_errors.some((item) => !item.resolved) ? "needs attention" : "clear"}
          </p>
          {(["invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total"] as const).map(
            (field) => (
              <label key={field} className="block text-sm">
                {field.replaceAll("_", " ")}
                <input
                  className="mt-1 w-full rounded border px-3 py-2"
                  value={invoice[field] ?? ""}
                  required={field === "currency"}
                  minLength={field === "currency" ? 3 : undefined}
                  maxLength={field === "currency" ? 3 : undefined}
                  onChange={(event) => updateInvoice(index, { [field]: event.target.value || null })}
                />
              </label>
            ),
          )}
          {invoice.line_items.map((line, lineIndex) => (
            <div key={line.id} className="grid gap-2 md:grid-cols-4">
              <input
                aria-label={`Description ${line.line_number}`}
                className="rounded border px-2 py-1"
                value={line.description ?? ""}
                onChange={(event) => {
                  const line_items = invoice.line_items.map((item, itemIndex) =>
                    itemIndex === lineIndex ? { ...item, description: event.target.value } : item,
                  );
                  updateInvoice(index, { line_items });
                }}
              />
              <input
                aria-label={`Quantity ${line.line_number}`}
                className="rounded border px-2 py-1"
                value={line.quantity ?? ""}
                onChange={(event) => {
                  const line_items = invoice.line_items.map((item, itemIndex) =>
                    itemIndex === lineIndex ? { ...item, quantity: event.target.value } : item,
                  );
                  updateInvoice(index, { line_items });
                }}
              />
              <input
                aria-label={`Price ${line.line_number}`}
                className="rounded border px-2 py-1"
                value={line.unit_price ?? ""}
                onChange={(event) => {
                  const line_items = invoice.line_items.map((item, itemIndex) =>
                    itemIndex === lineIndex ? { ...item, unit_price: event.target.value } : item,
                  );
                  updateInvoice(index, { line_items });
                }}
              />
              <input
                aria-label={`Line total ${line.line_number}`}
                className="rounded border px-2 py-1"
                value={line.line_total ?? ""}
                onChange={(event) => {
                  const line_items = invoice.line_items.map((item, itemIndex) =>
                    itemIndex === lineIndex ? { ...item, line_total: event.target.value } : item,
                  );
                  updateInvoice(index, { line_items });
                }}
              />
            </div>
          ))}
          <button className="rounded-md bg-brand px-4 py-2 text-sm text-white disabled:opacity-60" disabled={saving} type="submit">
            Save corrections
          </button>
          <ul className="text-sm text-rose-700">
            {invoice.validation_errors.map((item) => (
              <li key={item.id}>{item.message}</li>
            ))}
          </ul>
        </form>
      ))}
    </section>
  );
}
