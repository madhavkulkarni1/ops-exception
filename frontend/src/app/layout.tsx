import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "OpsException Agent Console",
  description: "Deterministic invoice guardrail, HITL approval, and audit console",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}