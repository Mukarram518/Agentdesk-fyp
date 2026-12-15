/**
 * Baseline Next.js HTTP Security Header Configuration (Phase 16 Stage 1).
 *
 * Security invariants:
 * - Preserves dynamic single-origin `Content-Security-Policy: frame-ancestors ...`
 *   and `X-Frame-Options` stripping enforced by `frontend/proxy.ts` on `/widget/embed`.
 * - Applies clickjacking defense (`X-Frame-Options: DENY` + `frame-ancestors 'none'`)
 *   and baseline hardening headers across all dashboard and auth routes.
 * - Restricts browser microphone permissions strictly to `/voice`.
 */

export interface NextSecurityHeaderEntry {
  key: string;
  value: string;
}

export interface NextSecurityHeaderRule {
  source: string;
  headers: NextSecurityHeaderEntry[];
}

export function buildNextSecurityHeaders(
  options: { isProduction?: boolean } = {}
): NextSecurityHeaderRule[] {
  const isProduction = Boolean(options.isProduction);

  const globalHeaders: NextSecurityHeaderEntry[] = [
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    {
      key: "Permissions-Policy",
      value: "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
    },
  ];

  if (isProduction) {
    globalHeaders.push({
      key: "Strict-Transport-Security",
      value: "max-age=31536000; includeSubDomains",
    });
  }

  return [
    {
      source: "/:path*",
      headers: globalHeaders,
    },
    {
      source: "/voice",
      headers: [
        {
          key: "Permissions-Policy",
          value: "camera=(), geolocation=(), microphone=(self), payment=(), usb=()",
        },
      ],
    },
    {
      source: "/voice/:path*",
      headers: [
        {
          key: "Permissions-Policy",
          value: "camera=(), geolocation=(), microphone=(self), payment=(), usb=()",
        },
      ],
    },
    {
      // Apply frame protections everywhere except `/widget/embed`, which uses `frontend/proxy.ts`
      // for per-tenant validated `frame-ancestors` CSP without conflicting `X-Frame-Options`.
      source: "/((?!widget/embed(?:/|$)).*)",
      headers: [
        { key: "X-Frame-Options", value: "DENY" },
        {
          key: "Content-Security-Policy",
          value:
            "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'",
        },
      ],
    },
  ];
}
