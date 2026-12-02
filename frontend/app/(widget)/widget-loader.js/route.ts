import { resolveServerBackendBaseUrl } from "@/lib/widget/csp";
import {
  WIDGET_LOADER_CACHE_CONTROL,
  buildWidgetLoaderScript,
} from "@/lib/widget/loader-script";

/**
 * Public Embeddable Widget Loader Endpoint (`/widget-loader.js`).
 *
 * Security invariants:
 * - Serves self-contained vanilla JS with zero React or backend secret exposure.
 * - Injects only the validated public backend API base URL (never internal secrets or tokens).
 * - Sets strict MIME type (`application/javascript; charset=utf-8`), `X-Content-Type-Options: nosniff`,
 *   and short-lived public caching (`Cache-Control: public, max-age=300`).
 */
export async function GET(): Promise<Response> {
  const apiBaseUrl = resolveServerBackendBaseUrl();
  const script = buildWidgetLoaderScript({ apiBaseUrl });

  return new Response(script, {
    status: 200,
    headers: {
      "Content-Type": "application/javascript; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": WIDGET_LOADER_CACHE_CONTROL,
    },
  });
}
