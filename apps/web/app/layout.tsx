import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = { title: "JARVIS" };
export const viewport: Viewport = { themeColor: "#050b16" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="pl">
      <body>{children}</body>
    </html>
  );
}
