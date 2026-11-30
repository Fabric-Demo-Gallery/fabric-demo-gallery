export async function readDeploymentError(response: Response): Promise<string> {
  const fallback = `Gallery backend request failed (HTTP ${response.status}). Check Monitoring before retrying.`;
  const text = await response.text();
  if (!text.trim()) return fallback;
  if (/^\s*</.test(text)) return fallback;
  try {
    const value: unknown = JSON.parse(text);
    if (value && typeof value === "object") {
      const detail = "detail" in value ? value.detail : "message" in value ? value.message : null;
      if (typeof detail === "string") return detail.slice(0, 2000);
      if (Array.isArray(detail)) {
        const messages = detail.flatMap((item: unknown) =>
          item && typeof item === "object" && "msg" in item && typeof item.msg === "string"
            ? [item.msg] : []
        );
        if (messages.length) return `Invalid deployment request: ${messages.join("; ").slice(0, 1000)}`;
      }
    }
    return fallback;
  } catch {
    return text.slice(0, 300);
  }
}
