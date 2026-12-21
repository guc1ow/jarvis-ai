import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = { title: "JARVIS" };
export const viewport: Viewport = { themeColor: "#050b16" };
// The nonce in proxy.ts is new for each request, so pages cannot be built in advance.
export const dynamic = "force-dynamic";

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="pl">
      <body>{children}</body>
    </html>
  );
}
