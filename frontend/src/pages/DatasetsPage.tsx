import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError, errorMessage } from "../api/client";
import type { BrowseListing, DatasetColorMode, DatasetImage, DatasetState, FolderEntry } from "../api/types";
import { about, useLatest, useLive } from "../app/live";
import { useUploads } from "../app/uploads";
import { formatDate } from "../lib/format";
import { useAssetDelete } from "../lib/useAssetDelete";
import { CloneDialog } from "../components/CloneDialog";
import { ConvertDialog, MODE_LABEL } from "../components/ConvertDialog";
import { DatasetCheckpoints } from "../components/DatasetCheckpoints";
import { DatasetUploadDialog } from "../components/DatasetUpload";
import { MergeDialog } from "../components/MergeDialog";
import { RenameDialog, type RenameTarget } from "../components/RenameDialog";
import { ArchivedNotice, scoped, useProject } from "../app/project";
import { Modal } from "../components/Modal";
import { Icon, IconButton } from "../components/Icons";
import { usePaging } from "../components/Pager";
import { PageHeader } from "../components/PageHeader";
import { SplitDialog } from "../components/SplitDialog";
import { TableCard } from "../components/TableCard";
import { useToast } from "../components/ToastProvider";

export function imageUrl(image: DatasetImage, projectId: number): string {
  const base = `/api/dataset-image?project_id=${projectId}&path=${encodeURIComponent(image.relative)}`;
  return image.overlay && image.mask_relative ? `${base}&mask=${encodeURIComponent(image.mask_relative)}` : base;
}

const BackIcon = () => <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg>;
const NextIcon = () => <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>;
const day = (value: string) => String(value || "").match(/^(\d{4}-\d{2}-\d{2})/)?.[1] ?? "";

export function DatasetsPage() {
  const project = useProject();
  const toast = useToast();
  const [listing, setListing] = useState<BrowseListing | null>(null);
  const [reviewMode, setReviewMode] = useState(false);
  const [error, setError] = useState("");
  const [imageIndex, setImageIndex] = useState<number | null>(null);
  const [folderQuery, setFolderQuery] = useState("");
  const [imageQuery, setImageQuery] = useState("");
  const [stateFilter, setStateFilter] = useState<"all" | DatasetState>("all");
  const [typeFilter, setTypeFilter] = useState<"all" | DatasetColorMode>("all");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [newestFirst, setNewestFirst] = useState(false);
  const [splitting, setSplitting] = useState<FolderEntry | null>(null);
  const [cloning, setCloning] = useState<FolderEntry | null>(null);
  const [converting, setConverting] = useState<FolderEntry | null>(null);
  const [trained, setTrained] = useState<FolderEntry | null>(null);
  const [renaming, setRenaming] = useState<RenameTarget | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [merging, setMerging] = useState<string[] | null>(null);
  const [showFilters, setShowFilters] = useState(false);
  const [uploading, setUploading] = useState(false);
  const listingRef = useRef<string | null>(null);

  const latest = useLatest();
  const browse = useCallback((relative: string, review: boolean) => api<BrowseListing>(
    scoped(`/api/browse?path=${encodeURIComponent(relative || "")}${review ? "&review=anomalies" : ""}`, project.id)), [project.id]);
  const load = useCallback(async (relative: string, review = false) => {
    const ticket = latest.take();
    try {
      const next = await browse(relative, review);
      if (!latest.isLatest(ticket)) return;
      setReviewMode(review);
      listingRef.current = review ? null : next.relative;
      setListing(next);
      setImageIndex(null);
      setError("");
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(errorMessage(failure));
    }
  }, [browse, latest]);

  useEffect(() => { void load(""); }, [load]);

  // Someone (here or elsewhere) changed this project's datasets: reload the folder shown, in place. Search, filters,
  // sorting, the page of the list and the picture being viewed stay as they are.
  const shown = useRef({ relative: "", review: false });
  shown.current = { relative: listing?.relative ?? "", review: reviewMode };
  const refresh = useCallback(async () => {
    const { relative, review } = shown.current;
    const ticket = latest.take();
    try {
      const next = await browse(relative, review);
      if (latest.isLatest(ticket)) { setListing(next); setError(""); }
    } catch (failure) {
      if (!latest.isLatest(ticket)) return;
      if (failure instanceof ApiError && failure.status === 404 && relative) {
        toast(`${relative.split("/")[0]} is no longer there.`, { tone: "warn" });
        void load("");
      }
    }
  }, [browse, latest, load, toast]);
  useLive(about(["dataset"], project.id), () => void refresh());
  const remove = useAssetDelete(project, () => load(""));

  // A dataset finished uploading in the background: show it in the list (the filters are cleared so it is visible).
  const { version: uploadsFinished } = useUploads();
  useEffect(() => {
    if (uploadsFinished === 0) return;
    setFolderQuery("");
    setStateFilter("all");
    setTypeFilter("all");
    setFrom("");
    setTo("");
    if (listingRef.current === "") void load("");
  }, [uploadsFinished, load]);

  const folders = listing?.folders ?? [];
  // Ready / needs split only mean something for the datasets themselves (the top level of the project).
  const topLevel = Boolean(listing) && listing!.relative === "" && !reviewMode;
  const badRange = topLevel && Boolean(from && to && from > to);
  // The search and the filters are for the list of datasets; inside a dataset there are only a few folders.
  const filtering = topLevel && (Boolean(folderQuery.trim()) || stateFilter !== "all" || typeFilter !== "all" || Boolean(from || to));
  const stateCounts = useMemo(() => ({
    all: folders.length, ready: folders.filter((f) => f.state === "ready").length,
    needs_split: folders.filter((f) => f.state === "needs_split").length,
    other: folders.filter((f) => f.state === "other").length,
  }), [folders]);
  const typeCounts = useMemo(() => {
    const counts: Record<DatasetColorMode, number> = { rgb: 0, hsv: 0, hs: 0, hue: 0, lab_a: 0 };
    for (const folder of folders) counts[folder.color_mode ?? "rgb"] += 1;
    return counts;
  }, [folders]);
  const filteredFolders = useMemo(() => {
    if (badRange) return [];
    const needle = topLevel ? folderQuery.trim().toLowerCase() : "";
    const matching = folders.filter((folder) => {
      const when = day(folder.modified_at);
      return (!needle || folder.name.toLowerCase().includes(needle))
        && (!topLevel || (stateFilter === "all" || folder.state === stateFilter)
          && (typeFilter === "all" || folder.color_mode === typeFilter)
          && (!(from || to) || (Boolean(when) && !(from && when < from) && !(to && when > to))));
    });
    // The latest completed upload or split first (the same moment, by name).
    return topLevel && newestFirst
      ? [...matching].sort((a, b) => (b.modified_at || "").localeCompare(a.modified_at || "") || a.name.localeCompare(b.name))
      : matching;
  }, [folders, folderQuery, topLevel, stateFilter, typeFilter, from, to, badRange, newestFirst]);
  const { slice: folderRows, paging: folderPaging } = usePaging(
    filteredFolders, `${listing?.relative}|${folderQuery}|${stateFilter}|${typeFilter}|${from}|${to}|${newestFirst}`);
  // Row actions, only on the datasets of the project (never on the folders inside one, such as its test folder):
  // split (one that needs it), clone (any), convert (a clone that has not been converted yet) in an active project,
  // and delete (administrators).
  const canDelete = topLevel && remove.isAdmin;
  const canChange = topLevel && project.acceptsNewAssets;
  const showActions = topLevel; // every dataset can show the checkpoints trained on it
  // Datasets are chosen for a merge with the checkbox of their row (only ready ones can be merged).
  const canMerge = topLevel && project.acceptsNewAssets;
  const chosenHere = chosen.filter((name) => folders.some((folder) => folder.name === name));
  const toggle = (name: string) => setChosen((now) => (now.includes(name) ? now.filter((item) => item !== name) : [...now, name]));

  // The images of a folder, searchable by name; the viewer steps through the searched list.
  const allImages = listing?.images ?? [];
  const images = useMemo(() => {
    const needle = imageQuery.trim().toLowerCase();
    return needle ? allImages.filter((image) => image.name.toLowerCase().includes(needle)) : allImages;
  }, [allImages, imageQuery]);
  const { slice: imageRows, paging: imagePaging } = usePaging(images, `${listing?.relative}|${reviewMode}|${imageQuery}`, 24);
  // At the images stage (no subfolders) the folder block is not shown: the images card takes over.
  const atImages = Boolean(listing) && folders.length === 0 && allImages.length > 0;
  const hasMasks = Boolean(listing?.anomaly_review?.count);

  function up() {
    if (!listing) return;
    setImageQuery("");
    if (reviewMode) void load(listing.relative);
    else void load(listing.relative.split("/").slice(0, -1).join("/"));
  }

  function clearFilters() {
    setFolderQuery("");
    setStateFilter("all");
    setTypeFilter("all");
    setFrom("");
    setTo("");
  }

  const heading = listing?.image_kind === "anomaly_zones" ? "Anomaly zones"
    : listing?.image_kind === "anomaly" ? "Anomaly images" : "Images";
  const truncated = listing && listing.image_total > allImages.length
    ? `Showing ${allImages.length} of ${listing.image_total} images.` : "";
  const current = imageIndex === null ? null : images[imageIndex];
  // The picture being viewed stays the same one when the list is reloaded (it closes only if it is gone).
  const imageKey = (image: DatasetImage) => `${image.relative}|${image.mask_relative ?? ""}`;
  const viewing = useRef<string | null>(null);
  useEffect(() => { viewing.current = current ? imageKey(current) : null; }, [imageIndex]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (imageIndex === null || !viewing.current) return;
    const at = images.findIndex((image) => imageKey(image) === viewing.current);
    if (at !== imageIndex) setImageIndex(at === -1 ? null : at);
  }, [images]); // eslint-disable-line react-hooks/exhaustive-deps
  // Whatever was selected before moving to another picture goes with it.
  useEffect(() => { window.getSelection()?.removeAllRanges(); }, [imageIndex]);

  return (
    <>
      <PageHeader title="Datasets" />
      <main>
        <ArchivedNotice project={project} />
        {!atImages && (
        <TableCard id="dataset-folders"
          title={listing && (listing.relative !== "" || reviewMode) ? (
            // Where you are inside the project's datasets (nothing at the top level).
            <span className="path-title">
              <button className="icon-button" id="dataset-up" type="button" aria-label="Up one folder" onClick={up}>
                <BackIcon />
              </button>
              <span className="path-text" id="dataset-path">{listing.relative}{reviewMode ? " · anomaly review" : ""}</span>
            </span>
          ) : undefined}
          search={folderQuery} onSearch={topLevel ? setFolderQuery : undefined} searchLabel="Search datasets" searchPlaceholder="Search datasets"
          paging={folders.length ? folderPaging : undefined}
          actions={(
            <>
              {topLevel && (
                <button type="button" className="icon-act" aria-label="Newest first" id="dataset-sort-toggle"
                  data-tip={newestFirst ? "Newest first: on" : "Newest first"} data-tip-hint="Put the latest uploaded, split or cloned datasets at the top."
                  aria-pressed={newestFirst} onClick={() => setNewestFirst(!newestFirst)}>
                  <Icon name="sort" size={17} className="" />
                </button>
              )}
              {topLevel && (
                <button type="button" className="icon-act" aria-label="Filter datasets" data-tip="Filter" data-tip-hint="Narrow the list by status or by date." id="dataset-filter-toggle"
                  aria-pressed={showFilters || stateFilter !== "all" || typeFilter !== "all" || Boolean(from || to)} onClick={() => setShowFilters(!showFilters)}>
                  <Icon name="filter" size={17} className="" />
                </button>
              )}
              {hasMasks && !reviewMode && listing?.anomaly_review && (
                <button id="review-anomalies" type="button"
                  onClick={() => load(listing.anomaly_review?.dataset_relative || listing.relative, true)}>
                  Review anomalies ({listing.anomaly_review.count})
                </button>
              )}
              {canMerge && (
                <button type="button" id="merge-datasets" className="secondary" disabled={chosenHere.length < 2}
                  title={chosenHere.length < 2 ? "Tick two or more datasets in the list to merge them" : `Merge the ${chosenHere.length} chosen datasets`}
                  onClick={() => setMerging(chosenHere)}>
                  Merge{chosenHere.length ? ` (${chosenHere.length})` : ""}
                </button>
              )}
              {topLevel && (
                <button type="button" id="upload-dataset" disabled={!project.acceptsNewAssets}
                  title={project.acceptsNewAssets ? "Upload a zip, images or a folder" : "This project is archived"}
                  onClick={() => setUploading(true)}>Upload dataset</button>
              )}
            </>
          )}
          filters={topLevel && (showFilters || stateFilter !== "all" || typeFilter !== "all" || from || to) ? (
            <>
              <div>
                <label htmlFor="dataset-status-filter">Status</label>
                <select id="dataset-status-filter" value={stateFilter} onChange={(event) => setStateFilter(event.target.value as "all" | DatasetState)}>
                  <option value="all">All ({stateCounts.all})</option>
                  <option value="ready">Ready ({stateCounts.ready})</option>
                  <option value="needs_split">Needs split ({stateCounts.needs_split})</option>
                  <option value="other">Not arranged ({stateCounts.other})</option>
                </select>
              </div>
              <div>
                <label htmlFor="dataset-type-filter">Type</label>
                <select id="dataset-type-filter" value={typeFilter} onChange={(event) => setTypeFilter(event.target.value as "all" | DatasetColorMode)}>
                  <option value="all">All ({stateCounts.all})</option>
                  <option value="rgb">RGB ({typeCounts.rgb})</option>
                  <option value="hsv">HSV ({typeCounts.hsv})</option>
                  <option value="hs">HS ({typeCounts.hs})</option>
                  <option value="hue">Hue ({typeCounts.hue})</option>
                  <option value="lab_a">Lab A ({typeCounts.lab_a})</option>
                </select>
              </div>
              <div>
                <label htmlFor="dataset-from">From</label>
                <input id="dataset-from" type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
              </div>
              <div>
                <label htmlFor="dataset-to">To</label>
                <input id="dataset-to" type="date" value={to} onChange={(event) => setTo(event.target.value)} />
              </div>
              <button className="secondary" id="dataset-clear" type="button" disabled={!filtering} onClick={clearFilters}>Clear filters</button>
              <p className="warn" id="dataset-filter-error" role="alert">{badRange ? "The start date is later than the end date." : ""}</p>
            </>
          ) : undefined}>
          {error ? <p className="table-empty" role="alert">{error}</p>
            : !listing ? <p className="table-empty">Loading…</p>
              : folders.length === 0 ? <p className="table-empty">This folder is empty.</p>
                : filteredFolders.length === 0 ? <p className="table-empty">No folder matches this search or filter.</p> : (
                  <table className="data-table" id="folder-list">
                    <thead>
                      <tr>
                        {canMerge && <th aria-label="Choose for a merge" />}
                        <th>Folder</th>{topLevel && <th>Status</th>}<th className="num">Images</th>
                        {topLevel && <><th>Train</th><th>Test</th><th>Modified</th></>}
                        {showActions && <th />}
                      </tr>
                    </thead>
                    <tbody>
                      {folderRows.map((folder) => (
                        <tr key={folder.relative} className="clickable" onClick={() => load(folder.relative)}>
                          {canMerge && (
                            <td onClick={(event) => event.stopPropagation()}>
                              <input type="checkbox" aria-label={`Choose ${folder.name} for a merge`} checked={chosen.includes(folder.name)}
                                onChange={() => toggle(folder.name)} />
                            </td>
                          )}
                          <td className="cell-wrap">
                            <button type="button" className="name-cell" onClick={() => load(folder.relative)}>{folder.name}</button>
                            {folder.categories && folder.categories.length > 0 && (
                              <div className="meta">
                                Multi-class · {folder.categories.length} categories: {folder.categories.map((item) => item.name).join(", ")}
                              </div>
                            )}
                            {folder.clone && (
                              <div className="meta clone-note">
                                Clone of {folder.clone.from}{folder.clone.converted_to ? ` · ${MODE_LABEL[folder.clone.converted_to]}` : ""}
                              </div>
                            )}
                          </td>
                          {topLevel && (
                            <td>
                              <StateBadge state={folder.state} />
                              {folder.state === "needs_split" && <div className="meta">{folder.source_good} good · {folder.source_bad} anomaly</div>}
                            </td>
                          )}
                          <td className="num muted">{folder.images}</td>
                          {topLevel && (
                            <>
                              <td className="muted">{folder.state === "ready" ? folder.train_good : "–"}</td>
                              <td className="muted">{folder.state === "ready" ? `${folder.test_good} good · ${folder.test_bad} anomaly` : "–"}</td>
                              <td className="muted">{formatDate(folder.modified_at) || "–"}</td>
                            </>
                          )}
                          {showActions && (
                            <td onClick={(event) => event.stopPropagation()}>
                              <div className="row-actions">
                                <IconButton icon="checkpoints" label={`Checkpoints trained on ${folder.name}`} tip="Trained checkpoints"
                                  hint="See and download the checkpoints trained on this dataset." onClick={() => setTrained(folder)} />
                                {canChange && folder.state === "needs_split" && (
                                  <button type="button" className="secondary small" aria-label={`Split dataset ${folder.name}`}
                                    data-tip="Split dataset" data-tip-hint="Divide its good and anomaly folders into train and test."
                                    onClick={() => setSplitting(folder)}>Split</button>
                                )}
                                {canChange && (
                                  <IconButton icon="copy" label={`Clone dataset ${folder.name}`} tip="Clone dataset"
                                    hint="Make an independent copy to experiment on. The original is never changed."
                                    onClick={() => setCloning(folder)} />
                                )}
                                {canChange && folder.clone && !folder.clone.converted_to && (
                                  <IconButton icon="palette" label={`Convert colours of ${folder.name}`} tip="Convert colours"
                                    hint="Turn this clone's images into HSV, HS, Hue or Lab A. You pick the mode next."
                                    onClick={() => setConverting(folder)} />
                                )}
                                {canDelete && (
                                  <IconButton icon="edit" label={`Rename dataset ${folder.name}`} tip="Rename dataset"
                                    hint="Give it another name. Runs, sessions and evaluations that used it are updated."
                                    onClick={() => setRenaming({ kind: "dataset", name: folder.name, existing: folders.map((item) => item.name) })} />
                                )}
                                {canDelete && (
                                  <IconButton icon="trash" danger label={`Delete dataset ${folder.name}`} tip="Delete dataset"
                                    hint="Remove it and all its images from the server for good." onClick={() => remove.ask({
                                    title: `Delete dataset ${folder.name}?`, path: `datasets/${encodeURIComponent(folder.name)}`, label: folder.name,
                                    message: `All ${folder.images} images and masks of this dataset are removed from the server. Checkpoints trained on it are kept. This cannot be undone.`,
                                  })} />
                                )}
                              </div>
                            </td>
                          )}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
        </TableCard>
        )}

        {allImages.length > 0 && (
          <TableCard id="image-section"
            title={(
              <span className="path-title">
                {atImages && (
                  <button className="icon-button" id="dataset-up" type="button" aria-label="Up one folder" onClick={up}><BackIcon /></button>
                )}
                <span id="image-heading">{heading}</span>
              </span>
            )}
            search={imageQuery} onSearch={setImageQuery} searchLabel="Search images by name" searchPlaceholder="Search images"
            note={truncated || undefined} paging={imagePaging} pageSizes={[24, 48, 96, 200]}>
            {images.length === 0 ? <p className="table-empty">No image matches this search.</p> : (
              <div className="image-grid" id="image-grid">
                {imageRows.map((image, offset) => {
                  const index = imagePaging.page * imagePaging.size + offset;
                  return (
                    <button key={image.relative + (image.mask_relative ?? "")} type="button" onClick={() => setImageIndex(index)}>
                      <img src={imageUrl(image, project.id)} alt={image.name} loading="lazy" />
                      <span>{image.name}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </TableCard>
        )}

        {remove.dialog}
        <SplitDialog folder={splitting} existing={folders.map((folder) => folder.name)} project={project}
          canReplace={remove.isAdmin && topLevel} onClose={() => setSplitting(null)}
          onDone={async (message) => { toast(message); await load(listing?.relative ?? ""); }} />
        <CloneDialog folder={cloning} existing={folders.map((folder) => folder.name)} project={project}
          onClose={() => setCloning(null)} onDone={async (message) => { toast(message); await load(listing?.relative ?? ""); }} />
        <ConvertDialog folder={converting} project={project} onClose={() => setConverting(null)}
          onDone={async (message) => { toast(message); await load(listing?.relative ?? ""); }} />
        <RenameDialog target={renaming} project={project} onClose={() => setRenaming(null)}
          onDone={async (message) => { toast(message); setChosen([]); await load(listing?.relative ?? ""); }} />
        <MergeDialog names={merging} existing={folders.map((folder) => folder.name)} project={project} onClose={() => setMerging(null)}
          onDone={async (message) => { toast(message); setChosen([]); await load(listing?.relative ?? ""); }} />
        <DatasetCheckpoints folder={trained} project={project} onClose={() => setTrained(null)} />
        <DatasetUploadDialog open={uploading} project={project} onClose={() => setUploading(false)} />

        <section className="card" id="dataset-detail">
          {!error && listing ? <Detail listing={listing} /> : null}
        </section>

        <Modal id="image-view" className="modal image-modal" open={current !== null} bodyClassName={null}
          onClose={() => setImageIndex(null)} title={current?.name ?? "Image"}
          meta={current && imageIndex !== null
            ? `${current.overlay ? "Anomaly zones from mask" : "Image"} · ${imageIndex + 1} / ${images.length}` : ""}
          onKeyDown={(event) => {
            if (imageIndex === null) return;
            if (event.key === "ArrowLeft" && imageIndex > 0) {
              event.preventDefault();
              setImageIndex(imageIndex - 1);
            } else if (event.key === "ArrowRight" && imageIndex < images.length - 1) {
              event.preventDefault();
              setImageIndex(imageIndex + 1);
            }
          }}>
          {current && imageIndex !== null && (
            // A quick second click (stepping through images) must not start a text/picture selection.
            <div className="image-stage" onMouseDown={(event) => { if (event.detail > 1) event.preventDefault(); }}>
              <button className="icon-button" type="button" aria-label="Previous image" disabled={imageIndex === 0}
                onClick={() => setImageIndex(imageIndex - 1)}><BackIcon /></button>
              <img id="image-full" src={imageUrl(current, project.id)} alt={current.name} draggable={false} />
              <button className="icon-button" type="button" aria-label="Next image" disabled={imageIndex === images.length - 1}
                onClick={() => setImageIndex(imageIndex + 1)}><NextIcon /></button>
            </div>
          )}
        </Modal>
      </main>
    </>
  );
}

function StateBadge({ state }: { state: DatasetState }) {
  return state === "ready" ? <span className="badge b-ok">Ready</span>
    : state === "needs_split" ? <span className="badge b-warn">Needs split</span>
      : <span className="badge b-neutral" data-tip="Not arranged" data-tip-hint="It has no train/good folder and no separate good and bad folders.">Not arranged</span>;
}

function Detail({ listing }: { listing: BrowseListing }) {
  if (listing.image_kind === "anomaly_zones") {
    return <p className="ok">Showing anomaly zones from ground-truth masks on {listing.image_total} images.</p>;
  }
  if (listing.ready && listing.summary) {
    const counts = listing.summary;
    return (
      <>
        <p className="ok">Already ready for training.</p>
        <div className="counts">
          <span>train/good {counts.train_good}</span>
          <span>test/good {counts.test_good}</span>
          <span>test/bad {counts.test_bad}</span>
          <span>masks {counts.ground_truth_bad}</span>
        </div>
        {counts.categories && Object.keys(counts.categories).length > 0 && (
          <p className="meta">
            Multi-class: {Object.entries(counts.categories).map(([name, item]) =>
              `${name} (train ${item.train_good} · test ${item.test_good} good, ${item.test_bad} bad)`).join(" · ")}
          </p>
        )}
      </>
    );
  }
  if (listing.inside_ready) return <p className="ok">Part of ready dataset {listing.inside_ready}. No split needed.</p>;
  return null; // a dataset that needs a split is split from its row in the list
}
