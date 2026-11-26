import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router";

import { api, errorMessage } from "../api/client";
import type { Confusion, VisualizationRecord, VisualizationSummary } from "../api/types";
import { ArchivedNotice, projectPath, useProject } from "../app/project";
import { Modal } from "../components/Modal";
import { PageHeader } from "../components/PageHeader";
import { PostprocessNote } from "../components/PostprocessFields";
import { usePaging } from "../components/Pager";
import { TableCard } from "../components/TableCard";
import { VisualizationScores } from "../components/VisualizationScores";
import { formatDate, formatNumber } from "../lib/format";

/** The images of one visualisation: where each sits in the dataset, what it really is, what the model said, its score,
 * and the picture (original | heatmap or box) side by side. The threshold is the one the decisions were made with. */

const MODE_LABEL = { heatmap: "Heatmap", boxes: "Red bounding boxes" } as const;
type Pick = "all" | "good" | "bad";
type Outcome = "all" | "correct" | "missed" | "alarm";
type Order = "index" | "score-desc" | "score-asc";

const kind = (value: string) => (value === "bad" ? "anomaly" : "good");
const outcomeOf = (item: VisualizationRecord): Exclude<Outcome, "all"> => (item.correct ? "correct" : item.ground_truth === "bad" ? "missed" : "alarm");
const OUTCOME_LABEL: Record<Exclude<Outcome, "all">, string> = { correct: "Correct", missed: "Missed anomaly", alarm: "False alarm" };

/** What each of the four cases is called and means. */
const CASE = {
  tn: { code: "TN", name: "True negative", text: "Correctly classified good products." },
  fp: { code: "FP", name: "False positive", text: "Good products incorrectly flagged as defective (false alerts)." },
  fn: { code: "FN", name: "False negative", text: "Defective products incorrectly classified as good (missed anomalies)." },
  tp: { code: "TP", name: "True positive", text: "Correctly detected defective products." },
} as const;

/** The four cases of one class (or of the whole dataset): real class down, model result across. Each case shows its
 * count and its share of the real class (good products, or defective ones) and is a button that shows exactly those
 * images in the list below. */
function Matrix({ title, threshold, data, active, onPick }: {
  title: string; threshold?: string; data: Confusion; active: { truth: Pick; decision: Pick } | null;
  onPick: (truth: "good" | "bad", decision: "good" | "bad") => void;
}) {
  const percent = (count: number, of: number) => (of > 0 ? `${((count / of) * 100).toFixed(1)}%` : "–");
  const cell = (truth: "good" | "bad", decision: "good" | "bad", key: keyof typeof CASE, tone: string) => {
    const count = data[key], real = truth === "good" ? data.tn + data.fp : data.fn + data.tp, info = CASE[key];
    return (
      <td>
        <button type="button" className={`viz-cell ${tone}${active?.truth === truth && active?.decision === decision ? " on" : ""}`}
          aria-label={`${title}: ${info.name}, ${count} images, ${percent(count, real)} of the ${truth === "good" ? "good" : "defective"} images. ${info.text} Show them.`}
          onClick={() => onPick(truth, decision)}>
          <span className="viz-case"><b>{info.code}</b> {info.name}</span>
          <strong>{count}</strong>
          <em className="viz-pct">{percent(count, real)}</em>
          <span className="viz-text">{info.text}</span>
        </button>
      </td>
    );
  };
  return (
    <div className="viz-matrix">
      <h3>{title}{threshold && <span className="meta"> · threshold {threshold}</span>}</h3>
      <table>
        <thead><tr><th /><th scope="col">Model: good</th><th scope="col">Model: anomaly</th></tr></thead>
        <tbody>
          <tr><th scope="row">Real: good<br /><span className="meta">{data.tn + data.fp} images</span></th>{cell("good", "good", "tn", "ok")}{cell("good", "bad", "fp", "warn")}</tr>
          <tr><th scope="row">Real: anomaly<br /><span className="meta">{data.fn + data.tp} images</span></th>{cell("bad", "good", "fn", "warn")}{cell("bad", "bad", "tp", "ok")}</tr>
        </tbody>
      </table>
    </div>
  );
}

function Badge({ value }: { value: "good" | "bad" }) {
  return <span className={`badge ${value === "bad" ? "b-bad" : "b-ok"}`}>{kind(value)}</span>;
}

export function VisualizationPage() {
  const project = useProject();
  const { checkpoint = "", run = "" } = useParams();
  const [data, setData] = useState<{ summary: VisualizationSummary; records: VisualizationRecord[] } | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [truth, setTruth] = useState<Pick>("all");
  const [decision, setDecision] = useState<Pick>("all");
  const [outcome, setOutcome] = useState<Outcome>("all");
  const [category, setCategory] = useState("all");
  const [order, setOrder] = useState<Order>("index");
  const [viewing, setViewing] = useState<number | null>(null);
  const [scoring, setScoring] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setData(null);
    api<{ summary: VisualizationSummary; records: VisualizationRecord[] }>(
      `/api/visualization?project_id=${project.id}&checkpoint=${encodeURIComponent(checkpoint)}&name=${encodeURIComponent(run)}`)
      .then((payload) => { if (!cancelled) setData(payload); })
      .catch((failure) => { if (!cancelled) setError(errorMessage(failure)); });
    return () => { cancelled = true; };
  }, [project.id, checkpoint, run]);

  const records = data?.records ?? [];
  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matching = records.filter((item) => (!needle || item.image.toLowerCase().includes(needle))
      && (truth === "all" || item.ground_truth === truth) && (decision === "all" || item.decision === decision)
      && (outcome === "all" || outcomeOf(item) === outcome) && (category === "all" || item.category === category));
    return order === "index" ? matching : [...matching].sort((a, b) => (order === "score-desc" ? b.score - a.score : a.score - b.score));
  }, [records, query, truth, decision, outcome, category, order]);
  const { slice, paging } = usePaging(shown, `${query}|${truth}|${decision}|${outcome}|${category}|${order}`, 12);
  const filtering = Boolean(query.trim()) || truth !== "all" || decision !== "all" || outcome !== "all" || category !== "all";
  const imageUrl = (item: VisualizationRecord) => `/api/visualization-image?project_id=${project.id}&checkpoint=${encodeURIComponent(checkpoint)}`
    + `&name=${encodeURIComponent(run)}&panel=${encodeURIComponent(item.panel.replace(/^panels\//, ""))}`;
  const current = viewing === null ? null : shown[viewing];
  const summary = data?.summary;
  const matrix = summary?.matrix;
  const thresholdOf = (name: string | null) => summary?.thresholds?.find((item) => item.category === name);
  const pick = (cat: string | null, truth: "good" | "bad", decision: "good" | "bad") => {
    setTruth(truth); setDecision(decision); setOutcome("all"); setCategory(cat ?? "all");
    document.getElementById("viz-list")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const clear = () => { setQuery(""); setTruth("all"); setDecision("all"); setOutcome("all"); setCategory("all"); };

  function Meta({ item }: { item: VisualizationRecord }) {
    return (
      <div className="viz-meta">
        <span title="Where this image sits in the dataset">{item.category ? `${item.category} · ` : ""}{item.folder}</span>
        <span>Real <Badge value={item.ground_truth} /></span>
        <span>Model <Badge value={item.decision} /></span>
        <span className={`badge ${item.correct ? "b-ok" : "b-warn"}`}>{OUTCOME_LABEL[outcomeOf(item)]}</span>
        <span>Score <strong>{formatNumber(item.score, 5)}</strong></span>
        {item.threshold !== undefined && <span>Threshold <strong>{formatNumber(item.threshold, 5)}</strong></span>}
      </div>
    );
  }

  return (
    <>
      <PageHeader title={`${run} · ${checkpoint}`}>
        {summary && records.length > 0 && (
          <button type="button" className="secondary" id="viz-scores-open" onClick={() => setScoring(true)}>Scores</button>
        )}
        <Link className="button-link secondary" to={projectPath(project.id, "checkpoints")}>Back to checkpoints</Link>
      </PageHeader>
      <main>
        <ArchivedNotice project={project} />
        {error ? <section className="card"><p className="warn" role="alert">{error}</p></section> : !summary ? <p className="meta">Loading…</p> : (
          <>
            <section className="card" id="viz-summary">
              <dl className="kv">
                <dt>Draws</dt><dd>{MODE_LABEL[summary.mode]}</dd>
                <dt>Dataset</dt><dd>{summary.dataset}{summary.categories.length ? ` · categories ${summary.categories.join(", ")}` : ""}</dd>
                <dt>Threshold</dt>
                <dd id="viz-threshold-used">
                  {summary.threshold !== null && summary.threshold !== undefined ? (
                    <>{formatNumber(summary.threshold, 6)} <span className="meta">({summary.threshold_source}); an image at or above it is classified anomalous</span></>
                  ) : (
                    <>
                      {(summary.thresholds ?? []).map((item) => (
                        <div key={item.category ?? "all"}>{item.category}: {formatNumber(item.value, 6)} <span className="meta">({item.source})</span></div>
                      ))}
                      <span className="meta">An image at or above its class's threshold is classified anomalous.</span>
                    </>
                  )}
                </dd>
                {summary.postprocess?.label && (
                  <><dt>Post-processing</dt><dd id="viz-postprocess"><PostprocessNote post={summary.postprocess} summary={summary.postprocess_summary} /></dd></>
                )}
                <dt>Images</dt><dd>{summary.rendered}{summary.rendered < summary.samples ? ` drawn of ${summary.samples} test images` : " test images"} · {formatDate(summary.created_at_utc ?? "")}</dd>
              </dl>
            </section>

            {matrix && (
              <section className="card" id="viz-matrix">
                <h2>How the model classified the test images</h2>
                <p className="meta">Counted on all {summary.samples} test images{summary.categories.length ? ", each class on its own" : ""}
                  {summary.matrix_from_records ? " (worked out from this run's saved results)" : ""}. Each percentage is the share of its real
                  class: the good images, or the defective ones. Click a case to list its images.</p>
                <div className="viz-matrices">
                  {summary.categories.length === 0
                    ? <Matrix title="All images" data={matrix.all} active={truth !== "all" && decision !== "all" ? { truth, decision } : null}
                        onPick={(t, d) => pick(null, t, d)} />
                    : summary.categories.map((name) => matrix.categories[name] && (
                      <Matrix key={name} title={name} threshold={formatNumber(thresholdOf(name)?.value, 5)} data={matrix.categories[name]}
                        active={category === name && truth !== "all" && decision !== "all" ? { truth, decision } : null}
                        onPick={(t, d) => pick(name, t, d)} />
                    ))}
                </div>
              </section>
            )}

            <TableCard id="viz-list" title="Images" search={query} onSearch={setQuery} searchLabel="Search images by name" searchPlaceholder="Search images"
              paging={paging} pageSizes={[6, 12, 24, 48]}
              filters={(
                <>
                  <div>
                    <label htmlFor="viz-truth">Real class (from the dataset)</label>
                    <select id="viz-truth" value={truth} onChange={(event) => setTruth(event.target.value as Pick)}>
                      <option value="all">All</option><option value="good">Good</option><option value="bad">Anomaly</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="viz-decision">Model result</label>
                    <select id="viz-decision" value={decision} onChange={(event) => setDecision(event.target.value as Pick)}>
                      <option value="all">All</option><option value="good">Classified good</option><option value="bad">Classified anomaly</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="viz-outcome">Outcome</label>
                    <select id="viz-outcome" value={outcome} onChange={(event) => setOutcome(event.target.value as Outcome)}>
                      <option value="all">All</option><option value="correct">Correct</option><option value="missed">Missed anomaly</option><option value="alarm">False alarm</option>
                    </select>
                  </div>
                  {summary.categories.length > 0 && (
                    <div>
                      <label htmlFor="viz-category">Category</label>
                      <select id="viz-category" value={category} onChange={(event) => setCategory(event.target.value)}>
                        <option value="all">All</option>
                        {summary.categories.map((item) => <option key={item} value={item}>{item}</option>)}
                      </select>
                    </div>
                  )}
                  <div>
                    <label htmlFor="viz-order">Order</label>
                    <select id="viz-order" value={order} onChange={(event) => setOrder(event.target.value as Order)}>
                      <option value="index">Dataset order</option><option value="score-desc">Highest score first</option><option value="score-asc">Lowest score first</option>
                    </select>
                  </div>
                  <button className="secondary" id="viz-clear" type="button" disabled={!filtering} onClick={clear}>Clear filters</button>
                </>
              )}>
              {shown.length === 0 ? <p className="table-empty">{records.length ? "No image matches this search or filter." : "This visualization has no images."}</p> : (
                <ul className="viz-list" id="viz-items">
                  {slice.map((item, offset) => (
                    <li key={item.id} className="viz-item">
                      <Meta item={item} />
                      <div className="viz-captions" aria-hidden="true"><span>Original</span><span>{summary.mode === "boxes" ? "Red box" : "Heatmap"}</span></div>
                      <button type="button" className="viz-picture" aria-label={`Open ${item.image}`} onClick={() => setViewing(paging.page * paging.size + offset)}>
                        <img src={imageUrl(item)} alt={`${item.image}: original and ${summary.mode === "boxes" ? "bounding box" : "heatmap"}`} loading="lazy" />
                      </button>
                      <div className="viz-name">{item.image}</div>
                    </li>
                  ))}
                </ul>
              )}
            </TableCard>

            <VisualizationScores open={scoring} onClose={() => setScoring(false)} run={run} records={records} summary={summary} />

            <Modal id="viz-view" className="modal image-modal" open={current != null} bodyClassName={null} onClose={() => setViewing(null)}
              title={current?.image ?? "Image"} meta={current && viewing !== null ? `${viewing + 1} / ${shown.length}` : ""}
              onKeyDown={(event) => {
                if (viewing === null) return;
                if (event.key === "ArrowLeft" && viewing > 0) { event.preventDefault(); setViewing(viewing - 1); }
                else if (event.key === "ArrowRight" && viewing < shown.length - 1) { event.preventDefault(); setViewing(viewing + 1); }
              }}>
              {current && viewing !== null && (
                <div className="viz-viewer">
                  <Meta item={current} />
                  <div className="viz-captions" aria-hidden="true"><span>Original</span><span>{summary.mode === "boxes" ? "Red box" : "Heatmap"}</span></div>
                  <div className="image-stage">
                    <button className="icon-button" type="button" aria-label="Previous image" disabled={viewing === 0}
                      onClick={() => setViewing(viewing - 1)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg></button>
                    <img id="viz-full" src={imageUrl(current)} alt={current.image} draggable={false} />
                    <button className="icon-button" type="button" aria-label="Next image" disabled={viewing === shown.length - 1}
                      onClick={() => setViewing(viewing + 1)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg></button>
                  </div>
                </div>
              )}
            </Modal>
          </>
        )}
      </main>
    </>
  );
}
