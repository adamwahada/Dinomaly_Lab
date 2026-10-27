import { useMemo, useState } from "react";
import { Link } from "react-router";

import type { Project, ReadyDataset } from "../api/types";
import { projectPath } from "../app/project";
import { Icon } from "./Icons";

/** The Train page's list of datasets ready for training. The card keeps the height of the New training card beside it:
 * the title, the description and the search stay in place and only the list scrolls. The search filters by name as you
 * type. Selecting a dataset is the page's business (`onSelect`). */

const counts = (dataset: ReadyDataset) =>
  `${dataset.categories?.length ? `${dataset.categories.length} categories (${dataset.categories.map((item) => item.name).join(", ")}) · ` : ""}`
  + `train/good ${dataset.train_good} · test/good ${dataset.test_good} · test/bad ${dataset.test_bad} · masks ${dataset.masks}`;

export function ReadyDatasets({ datasets, error, selected, onSelect, project }: {
  datasets: ReadyDataset[] | null;
  error: string;
  selected: ReadyDataset | null;
  onSelect: (dataset: ReadyDataset) => void;
  project: Project;
}) {
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const shown = useMemo(
    () => (datasets ?? []).filter((dataset) => !needle || dataset.relative.toLowerCase().includes(needle) || dataset.name.toLowerCase().includes(needle)),
    [datasets, needle],
  );
  const total = datasets?.length ?? 0;

  return (
    <section className="card ready-card" aria-labelledby="ready-heading">
      <div className="ready-head">
        <span className="ready-icon" aria-hidden="true"><Icon name="folder" size={22} className="" /></span>
        <div>
          <h2 id="ready-heading">Ready datasets</h2>
          <p className="note">Only folders that already have train/good, test/good, and test/bad.</p>
        </div>
      </div>
      <div className="ready-search">
        <div className="ready-search-field">
          <Icon name="search" size={17} className="" />
          <input id="ready-search" type="text" value={query} placeholder="Search datasets…" autoComplete="off"
            aria-label="Search datasets" onChange={(event) => setQuery(event.target.value)} />
        </div>
        <span className="ready-count" id="ready-count" aria-live="polite">
          {datasets === null ? "…" : needle ? `${shown.length} of ${total}` : `${total} dataset${total === 1 ? "" : "s"}`}
        </span>
      </div>
      <div className="ready-scroll">
        <ul className="dataset-list" id="ready-list">
          {error ? <li className="meta">{error}</li>
            : datasets === null ? <li className="meta">Loading…</li>
              : total === 0 ? (
                <li className="meta">No ready dataset in this project yet. Split one on the <Link to={projectPath(project.id, "datasets")}>Datasets</Link> page.</li>
              )
                : shown.length === 0 ? <li className="meta" id="ready-none">No dataset matches this search.</li>
                  : shown.map((dataset) => {
                    const chosen = selected?.path === dataset.path;
                    return (
                      <li key={dataset.path}>
                        <button type="button" className={`ready-item${chosen ? " selected" : ""}`} aria-pressed={chosen} onClick={() => onSelect(dataset)}>
                          <Icon name="folder" size={22} className="ready-folder" />
                          <span className="ready-text"><strong>{dataset.relative}</strong><span className="meta">{counts(dataset)}</span></span>
                          <Icon name="chevright" size={18} className="ready-chevron" />
                        </button>
                      </li>
                    );
                  })}
        </ul>
      </div>
    </section>
  );
}
