import type { Creator } from "../api/types";

const initials = (name: string) =>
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
