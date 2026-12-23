import { questionSchema } from "./contracts";

type Endpoint = "health" | "ready" | "ask";

function failure(status: number, code: string) {
  return Response.json(
    { error: { code } },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

export async function forward(
  request: Request,
  endpoint: Endpoint,
): Promise<Response> {
  let body: string | undefined;
  if (endpoint === "ask") {
    // Local demo has no production identity. Reject cross-origin browser submissions.
    const origin = request.headers.get("origin");
    // Next may reconstruct request.url with localhost even when the browser uses
    // 127.0.0.1. Host is the browser's actual destination; forwarded headers are
    // deliberately not trusted to choose the allowed origin or backend target.
    const destination = new URL(request.url);
    const host = request.headers.get("host");
    if (host) destination.host = host;
    if (origin && origin !== destination.origin)
      return failure(403, "FORBIDDEN");
    try {
      const payload = questionSchema.safeParse(await request.json());
      if (!payload.success) return failure(422, "INVALID_INPUT");
      body = JSON.stringify(payload.data);
    } catch {
      return failure(422, "INVALID_INPUT");
    }
  }

  try {
    const backend = new URL(
      process.env.AEGIS_API_URL ?? "http://127.0.0.1:8000",
    );
    if (
      !["http:", "https:"].includes(backend.protocol) ||
      backend.username ||
      backend.password ||
      backend.pathname !== "/" ||
      backend.search ||
      backend.hash
    ) {
      return failure(503, "API_UNAVAILABLE");
    }
    const response = await fetch(new URL(`/${endpoint}`, backend), {
      method: endpoint === "ask" ? "POST" : "GET",
      headers: {
        Accept: "application/json",
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.any([
        request.signal,
        AbortSignal.timeout(endpoint === "ask" ? 100_000 : 8_000),
      ]),
    });
    // Do not forward backend cookies, HTML error pages, or infrastructure headers.
    if (!response.headers.get("content-type")?.includes("application/json")) {
      return failure(502, "VERIFICATION_FAILED");
    }
    return Response.json(await response.json(), {
      status: response.status,
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    const name =
      typeof error === "object" && error !== null && "name" in error
        ? error.name
        : null;
    return name === "TimeoutError"
      ? failure(504, "TIMEOUT")
      : failure(503, "API_UNAVAILABLE");
  }
}
