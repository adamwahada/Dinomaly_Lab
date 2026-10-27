// Display helpers shared by the pages (same output as the original dashboard).

/** "2026-10-21T05:03:00+00:00" -> "21/10/2026 05:03"; date-only values keep no time. */
export function formatDate(value: unknown): string {
  if (!value) return "";
  const match = String(value).trim().match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
  if (!match) return String(value);
  const date = `${match[3]}/${match[2]}/${match[1]}`;
  return match[4] ? `${date} ${match[4]}:${match[5]}` : date;
}

export function formatBytes(size: unknown): string {
  const units = ["B", "KB", "MB", "GB"];
  let value = Number(size) || 0;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export function formatNumber(value: unknown, digits?: number): string {
  const number = Number(value);
  if (!Number.isFinite(number)) return String(value);
  if (Number.isInteger(number) && digits === undefined) return String(number);
  return number.toFixed(digits ?? 4);
}

export function launcherName(value: { fullName?: string; username?: string } | null | undefined): string {
  return value ? value.fullName || value.username || "" : "";
}
