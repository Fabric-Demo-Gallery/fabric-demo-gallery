import { DEMOS } from "./demoCatalog";
import { industries } from "./industryCatalog";

export const FABBY_MESSAGE_LIMIT = 4000;
export const FABBY_HISTORY_LIMIT = 12000;
export const FABBY_BODY_LIMIT = 32768;
export const FABBY_ISSUES_URL = "https://github.com/Fabric-Demo-Gallery/fabric-demo-gallery/issues";

export interface FabbyMessage {
  role: "user" | "assistant";
  content: string;
}

export interface FabbySource {
  title: string;
  url: string;
}

export interface FabbyReply {
  reply: string;
  sources: FabbySource[];
}

export function fabbyPageLabel(path: string): string {
  const pathname = path.replace(/\/+$/, "") || "/";
  if (pathname === "/monitoring") return "Deployment Monitoring";
  if (pathname === "/stats") return "Gallery usage";
  if (pathname.startsWith("/demos/")) return DEMOS[pathname.slice(7)]?.title ?? "Demo details";
  if (pathname.startsWith("/industries/")) {
    return industries.find((industry) => industry.slug === pathname.slice(12))?.title ?? "Industry demos";
  }
  return "Demo Gallery";
}

export type FabbyAnswerBlock = { type: "paragraph" | "bullets" | "numbered"; lines: string[] };

export function fabbyAnswerBlocks(text: string): FabbyAnswerBlock[] {
  const blocks: FabbyAnswerBlock[] = [];
  let current: FabbyAnswerBlock | undefined;
  for (const line of text.replace(/\r\n/g, "\n").split("\n")) {
    if (!line.trim()) { current = undefined; continue; }
    const bullet = line.match(/^\s*[-*]\s+(.+)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.+)$/);
    const type = bullet ? "bullets" : numbered ? "numbered" : "paragraph";
    if (!current || current.type !== type) {
      current = { type, lines: [] };
      blocks.push(current);
    }
    current.lines.push(bullet?.[1] ?? numbered?.[1] ?? line);
  }
  return blocks;
}

export function buildFabbyHistory(
  history: FabbyMessage[],
  content: string,
  page: string,
): FabbyMessage[] {
  if (!content.trim() || content.length > FABBY_MESSAGE_LIMIT) {
    throw new Error("Please shorten your message to 4,000 characters after redaction.");
  }
  const messages: FabbyMessage[] = [
    ...history.slice(-10).map(({ role, content: text }) => ({ role, content: text })),
    { role: "user", content },
  ];
  const tooLarge = () =>
    messages.reduce((sum, message) => sum + message.content.length, 0) > FABBY_HISTORY_LIMIT ||
    new TextEncoder().encode(JSON.stringify({ messages, page })).length > FABBY_BODY_LIMIT;
  while (messages.length > 1 && tooLarge()) messages.splice(0, 2);
  if (tooLarge()) throw new Error("This message is too large to send. Please shorten it.");
  return messages;
}

const galleryPaths = new Set([
  "/",
  "/monitoring",
  ...Object.keys(DEMOS).map((id) => `/demos/${id}`),
  ...industries.map((industry) => `/industries/${industry.slug}`),
]);

export function safeFabbyLink(value: string): string | null {
  if (value === FABBY_ISSUES_URL) return FABBY_ISSUES_URL;
  if (!value.startsWith("/") || value.startsWith("//") || /[\\\s]/.test(value)) return null;
  try {
    const url = new URL(value, "https://www.fabricdemogallery.com");
    const pathname = url.pathname.replace(/\/+$/, "") || "/";
    if (url.origin !== "https://www.fabricdemogallery.com" || !galleryPaths.has(pathname)) return null;
    // Fabby can suggest a scenario, but cannot carry job IDs or other query data.
    const params = new URLSearchParams();
    if (pathname.startsWith("/demos/") && url.searchParams.get("mode") === "custom") {
      params.set("mode", "custom");
      const scenario = url.searchParams.get("scenario");
      if (scenario && /^[a-z0-9-]{1,64}$/.test(scenario)) params.set("scenario", scenario);
    }
    return pathname + (params.size ? `?${params}` : "");
  } catch {
    return null;
  }
}

/** Best-effort draft redaction; the backend also sanitizes every message. */
export function sanitizeFabbyText(value: string): string {
  return value
    .replace(/\bBearer\s+\S+/gi, "Bearer [redacted]")
    .replace(/\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g, "[redacted token]")
    .replace(/\b(?:AccountKey|SharedAccessSignature|SharedAccessKey|Password|Pwd)\s*=\s*[^;\s]+/gi, "[redacted credential]")
    .replace(/(["']?(?:api[-_]?key|access[-_]?token|refresh[-_]?token|client[-_]?secret|authorization|password)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;]+)/gi, "$1[redacted]")
    .replace(/https?:\/\/[^\s"'<>]+/gi, (url) => url.split(/[?#]/)[0])
    .replace(/\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi, "[redacted email]")
    .replace(/\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b/gi, "[redacted id]");
}

export function fabbyErrorDraft(error: string, guidance: string): string {
  return sanitizeFabbyText(
    `Help me understand this gallery error and suggest safe next steps.\n\nError:\n${error.slice(0, 2400)}\n\nGallery guidance:\n${guidance.slice(0, 1000)}`
  ).slice(0, FABBY_MESSAGE_LIMIT);
}
