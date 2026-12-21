import { type NextRequest, NextResponse } from "next/server";

const dev = process.env.NODE_ENV === "development";

/** Content Security Policy. Next.js reads the nonce from the request header and puts it on its own scripts. */
export function proxy(request: NextRequest) {
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  const csp = [
    "default-src 'self'",
    // Images only from this app: a remote image URL could carry data out of a chat.
    "img-src 'self' data:",
    "media-src 'self' blob:",
    `style-src 'self'${dev ? " 'unsafe-inline'" : ""}`,
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
  const headers = new Headers(request.headers);
  headers.set("content-security-policy", csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("content-security-policy", csp);
  return response;
}

export const config = { matcher: "/((?!api/|_next/static/).*)" };
