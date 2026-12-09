"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { DocumentItem, listDocuments } from "@/lib/api";
import { EmptyState, ErrorState, Loading } from "@/components/ui";

export default function ReviewQueuePage() {
  const [items, setItems] = useState<DocumentItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams({ status: "review_required", page_size: "50" });
    listDocuments(params)
      .then((page) => setItems(page.items))
      .catch((reason: Error) => setError(reason.message));
  }, []);

  if (error) return <ErrorState message={error} />;
  if (!items) return <Loading label="Loading review queue" />;
  if (!items.length) return <EmptyState title="Queue is clear" body="No document is waiting for manual review." />;

  return (
    <ul className="space-y-2">
      {items.map((item) => (
        <li key={item.id} className="rounded-lg bg-white px-4 py-3 shadow-sm">
          <Link className="font-medium text-brand" href={`/documents/${item.id}/review`}>
            {item.original_filename}
          </Link>
        </li>
      ))}
    </ul>
  );
}
