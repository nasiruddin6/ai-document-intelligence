"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useContext, useState } from "react";

const NAV = [
  ["/", "Dashboard"],
  ["/upload", "Upload"],
  ["/documents", "Documents"],
  ["/review", "Manual review"],
  ["/verification", "Verification"],
  ["/search", "Search"],
  ["/monitor", "Processing"],
];

export function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  return (
    <div className="min-h-screen md:grid md:grid-cols-[240px_1fr]">
      <aside className="border-b border-slate-200 bg-slate-950 text-slate-100 md:border-b-0 md:border-r">
        <div className="px-5 py-5">
          <p className="text-xs uppercase tracking-widest text-slate-400">Document intelligence</p>
          <p className="mt-1 text-lg font-semibold">Finance desk</p>
        </div>
        <nav className="flex gap-1 overflow-x-auto px-3 pb-3 md:block md:space-y-1 md:px-3" aria-label="Primary">
          {NAV.map(([href, label]) => {
            const active = href === "/" ? path === "/" : path.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                className={`block whitespace-nowrap rounded-md px-3 py-2 text-sm ${
                  active ? "bg-white text-slate-950" : "text-slate-300 hover:bg-slate-800"
                }`}
              >
                {label}
              </Link>
            );
          })}
        </nav>
      </aside>
      <div>
        <header className="flex items-center justify-between border-b border-slate-200 bg-white px-6 py-4">
          <h1 className="text-lg font-semibold">AI document desk</h1>
          <p className="text-xs text-slate-500">Live API</p>
        </header>
        <main className="px-4 py-6 sm:px-6">{children}</main>
      </div>
    </div>
  );
}

const TONES: Record<string, string> = {
  completed: "bg-emerald-100 text-emerald-800",
  extracted: "bg-emerald-50 text-emerald-700",
  processing: "bg-blue-100 text-blue-800",
  queued: "bg-blue-50 text-blue-700",
  failed: "bg-rose-100 text-rose-800",
  review_required: "bg-amber-100 text-amber-900",
  uploaded: "bg-slate-100 text-slate-700",
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <span className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-medium ${TONES[status] ?? "bg-slate-100"}`}>
      {status.replaceAll("_", " ")}
    </span>
  );
}

export function EmptyState({ title, body }: { title: string; body: string }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center" role="status">
      <p className="font-medium">{title}</p>
      <p className="mt-1 text-sm text-slate-500">{body}</p>
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <p className="text-sm text-slate-500" role="status">
      {label}…
    </p>
  );
}

export function ErrorState({ message }: { message: string }) {
  return (
    <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800" role="alert">
      {message}
    </div>
  );
}

type ToastApi = { push: (message: string) => void };
const ToastContext = createContext<ToastApi>({ push: () => undefined });

export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [message, setMessage] = useState<string | null>(null);
  return (
    <ToastContext.Provider
      value={{
        push: (next) => {
          setMessage(next);
          window.setTimeout(() => setMessage(null), 3500);
        },
      }}
    >
      {children}
      {message ? (
        <div className="fixed bottom-4 right-4 z-50 rounded-lg bg-slate-900 px-4 py-3 text-sm text-white shadow-lg" role="status">
          {message}
        </div>
      ) : null}
    </ToastContext.Provider>
  );
}
