import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EmptyState, ErrorState, StatusBadge } from "@/components/ui";
import { invalidFiles, parseErrorPayload } from "@/lib/api";

describe("status and errors", () => {
  it("shows a readable processing status", () => {
    render(<StatusBadge status="review_required" />);
    expect(screen.getByText("review required")).toBeInTheDocument();
  });

  it("shows an empty state", () => {
    render(<EmptyState title="No documents" body="Upload a file." />);
    expect(screen.getByRole("status")).toHaveTextContent("No documents");
  });

  it("shows an API error", () => {
    render(<ErrorState message="Database unavailable" />);
    expect(screen.getByRole("alert")).toHaveTextContent("Database unavailable");
  });

  it("reads the FastAPI error body", () => {
    const error = parseErrorPayload(503, { error: { code: "embedding_not_configured", message: "Semantic search is not configured." } });
    expect(error.code).toBe("embedding_not_configured");
    expect(error.message).toMatch(/not configured/);
  });

  it("rejects unsupported upload types", () => {
    const bad = new File(["x"], "notes.txt");
    const good = new File(["x"], "invoice.pdf");
    expect(invalidFiles([bad, good]).map((file) => file.name)).toEqual(["notes.txt"]);
  });
});
