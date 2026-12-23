import { z } from "zod";
import {
  answerSchema,
  errorMessages,
  healthSchema,
  readinessSchema,
  type HistoryMessage,
} from "./contracts";

export class ApiError extends Error {
  constructor(public readonly code: string) {
    super(errorMessages[code] ?? "Yêu cầu thất bại. Vui lòng thử lại sau.");
    this.name = "ApiError";
  }
}

const failureSchema = z.object({ error: z.object({ code: z.string() }) });

function transportFailure(error: unknown, fallbackCode: string): never {
  const name =
    typeof error === "object" && error !== null && "name" in error
      ? error.name
      : null;
  if (name === "AbortError") throw error;
  if (name === "TimeoutError") throw new ApiError("TIMEOUT");
  throw new ApiError(fallbackCode);
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch (error) {
    transportFailure(error, "VERIFICATION_FAILED");
  }
}

async function request(path: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(`/api/aegis/${path}`, { cache: "no-store", ...init });
  } catch (error) {
    transportFailure(error, "API_UNAVAILABLE");
  }
}

export async function ask(
  question: string,
  signal: AbortSignal,
  history: HistoryMessage[] = [],
) {
  const response = await request("ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, ...(history.length ? { history } : {}) }),
    signal: AbortSignal.any([signal, AbortSignal.timeout(105_000)]),
  });
  const payload = await readJson(response);
  if (!response.ok) {
    const failure = failureSchema.safeParse(payload);
    throw new ApiError(
      failure.success ? failure.data.error.code : "INTERNAL_ERROR",
    );
  }
  const parsed = answerSchema.safeParse(payload);
  if (!parsed.success) throw new ApiError("VERIFICATION_FAILED");
  return parsed.data;
}

export async function getHealth(signal: AbortSignal) {
  const response = await request("health", { signal });
  if (!response.ok) throw new ApiError("API_UNAVAILABLE");
  return healthSchema.parse(await readJson(response));
}

export async function getReadiness(signal: AbortSignal) {
  const response = await request("ready", { signal });
  // A 503 carries the actual warming/failed state; it is not a transport failure.
  if (!response.ok && response.status !== 503)
    throw new ApiError("API_UNAVAILABLE");
  const payload = readinessSchema.parse(await readJson(response));
  if (response.ok !== (payload.status === "ready"))
    throw new ApiError("VERIFICATION_FAILED");
  return payload;
}
