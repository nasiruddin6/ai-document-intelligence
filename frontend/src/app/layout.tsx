import type { Metadata } from "next";
import { Shell, ToastProvider } from "@/components/ui";
import "./globals.css";

export const metadata: Metadata = {
  title: "Document intelligence",
  description: "Upload, review, validate and search financial documents.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <ToastProvider>
          <Shell>{children}</Shell>
        </ToastProvider>
      </body>
    </html>
  );
}
