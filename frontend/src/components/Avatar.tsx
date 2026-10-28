import type { Attribution, Creator } from "../api/types";

export const initials = (name: string) =>
  name.split(/[\s._@-]+/).filter(Boolean).slice(0, 2).map((word) => word[0].toUpperCase()).join("") || "?";

// Soft background colours; the same person always gets the same one.
const HUES = [8, 28, 48, 100, 150, 190, 215, 260, 300, 335];

/** The creator's round initials badge (name and e-mail on hover). Nothing when the creator is unknown. */
export function Avatar({ person, label = "Created by" }: { person: Creator | null; label?: string }) {
  if (!person) return null;
  const hue = HUES[person.id % HUES.length];
  return (
    <span className="avatar" role="img" aria-label={`${label} ${person.name}`} title={`${label} ${person.name} (${person.email})`}
      style={{ background: `hsl(${hue} 55% 82%)`, color: `hsl(${hue} 45% 28%)` }}>
      {initials(person.name)}
    </span>
  );
}

/** Who launched a run: their round initials in the same green as the account badge in the sidebar; the name (and user
 * name) show in the app's own tooltip on hover or keyboard focus. Nothing when it is not known. */
export function Launcher({ person, label = "Launched by" }: { person: Attribution | Record<string, never> | null | undefined; label?: string }) {
  const who = person as Partial<Attribution> | null | undefined;
  const name = who?.fullName || who?.username || "";
  if (!name) return null;
  const user = who?.username && who.username !== name ? who.username : "";
  return (
    <span className="launcher" role="img" tabIndex={0} aria-label={`${label} ${name}${user ? ` (${user})` : ""}`}
      data-tip={name} data-tip-hint={user ? `${label} · ${user}` : label}>
      {initials(name)}
    </span>
  );
}
