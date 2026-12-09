"use client";

import { useEffect, useState } from "react";
import { countDocuments } from "@/lib/api";
import { ErrorState, Loading } from "@/components/ui";

const CARDS = [
  { key: "total", label: "Total documents", status: undefined },
  { key: "done", label: "Successfully processed", status: "completed" },
  { key: "processing", label: "Processing", status: "processing" },
  { key: "failed", label: "Failed", status: "failed" },
  { key: "review", label: "Manual review required", status: "review_required" },
] as const;

export default function DashboardPage() {
  const [counts, setCounts] = useState<Record<string, number> | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all(CARDS.map((card) => countDocuments(card.status).then((total) => [card.key, total] as const)))
      .then((rows) => setCounts(Object.fromEntries(rows)))
      .catch((reason: Error) => setError(reason.message));
  }, []);

  if (error) return <ErrorState message={error} />;
  if (!counts) return <Loading label="Loading document counts" />;

  return (
    <section className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
      {CARDS.map((card) => (
        <article key={card.key} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <p className="text-sm text-slate-500">{card.label}</p>
          <p className="mt-2 text-3xl font-semibold tabular-nums">{counts[card.key]}</p>
        </article>
      ))}
    </section>
  );
}
