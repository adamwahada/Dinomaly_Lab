import { useMemo, useState } from "react";

import type { VisualizationRecord, VisualizationSummary } from "../api/types";
import { formatNumber } from "../lib/format";
import { Modal } from "./Modal";
import { Pager, usePaging } from "./Pager";

type Truth = "all" | "good" | "bad";

const kind = (value: string) => (value === "bad" ? "anomaly" : "good");
const Badge = ({ value }: { value: "good" | "bad" }) => <span className={`badge ${value === "bad" ? "b-bad" : "b-ok"}`}>{kind(value)}</span>;

/** The score of every image of a visualisation, ranked from the highest score (rank 1, the image the model finds most
 * anomalous) to the lowest, with the real class from the dataset and the model's classification. The rank is over all
 * the images: filtering by real class or category hides rows but never renumbers them, so one can see where, say, the
 * defect images sit among everything else. */
export function VisualizationScores({ open, onClose, run, records, summary }: {
  open: boolean;
  onClose: () => void;
  run: string;
  records: VisualizationRecord[];
  summary: VisualizationSummary;
}) {
  const [lowestFirst, setLowestFirst] = useState(false);
  const [truth, setTruth] = useState<Truth>("all");
  const [category, setCategory] = useState("all");
  const [query, setQuery] = useState("");

  // Rank 1 = highest score; images with the same score share a rank.
  const ranked = useMemo(() => {
    const byScore = [...records].sort((a, b) => b.score - a.score || a.id - b.id);
    let rank = 0;
    return byScore.map((item, index) => {
      if (index === 0 || item.score !== byScore[index - 1].score) rank = index + 1;
      return { item, rank };
    });
  }, [records]);

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matching = ranked.filter(({ item }) => (truth === "all" || item.ground_truth === truth)
      && (category === "all" || item.category === category) && (!needle || item.image.toLowerCase().includes(needle)));
    return lowestFirst ? [...matching].reverse() : matching;
  }, [ranked, truth, category, query, lowestFirst]);
  const { slice, paging } = usePaging(shown, `${truth}|${category}|${query}|${lowestFirst}`, 25);
  const categories = summary.categories ?? [];
  const filtering = truth !== "all" || category !== "all" || Boolean(query.trim());
  const sampled = summary.rendered < summary.samples;
  const thresholds = summary.thresholds ?? [];

  return (
    <Modal id="viz-scores" className="modal history-modal" open={open} onClose={onClose} title="Scores"
      meta={`${run} · ${records.length} ${records.length === 1 ? "image" : "images"}, ranked from the highest score`}>
      <p className="meta" id="viz-scores-threshold">
        {thresholds.length > 1 || categories.length > 0
          ? <>An image at or above its class's threshold is classified anomaly: {thresholds.filter((item) => item.category).map((item) => `${item.category} ${formatNumber(item.value, 5)}`).join(", ")}.</>
          : summary.threshold !== null && summary.threshold !== undefined
            ? <>Threshold {formatNumber(summary.threshold, 6)}: an image at or above it is classified anomaly.</> : null}
        {sampled && ` Only the ${summary.rendered} images this run drew (of ${summary.samples} test images) are listed.`}
      </p>
      <div className="score-tools">
        <div>
          <label htmlFor="scores-truth">Real class (from the dataset)</label>
          <select id="scores-truth" value={truth} onChange={(event) => setTruth(event.target.value as Truth)}>
            <option value="all">All</option><option value="good">Good only</option><option value="bad">Anomaly only</option>
          </select>
        </div>
        {categories.length > 0 && (
          <div>
            <label htmlFor="scores-category">Category</label>
            <select id="scores-category" value={category} onChange={(event) => setCategory(event.target.value)}>
              <option value="all">All</option>
              {categories.map((item) => <option key={item} value={item}>{item}</option>)}
            </select>
          </div>
        )}
        <div>
          <label htmlFor="scores-search">Image</label>
          <input id="scores-search" type="search" placeholder="Search images" value={query} onChange={(event) => setQuery(event.target.value)} />
        </div>
        <button type="button" className="secondary" id="scores-order" aria-pressed={lowestFirst} onClick={() => setLowestFirst((now) => !now)}>
          {lowestFirst ? "Lowest first ↑" : "Highest first ↓"}
        </button>
        <button type="button" className="secondary" disabled={!filtering} onClick={() => { setTruth("all"); setCategory("all"); setQuery(""); }}>Clear filters</button>
      </div>
      {shown.length === 0 ? <p className="table-empty">{records.length ? "No image matches this filter." : "This visualization has no images."}</p> : (
        <>
          <p className="meta" role="status">{filtering ? `${shown.length} of ${records.length} images. Ranks are among all ${records.length}.` : `${records.length} images.`}</p>
          <div className="table-scroll">
            <table className="data-table nowrap" id="viz-scores-table">
              <thead>
                <tr>
                  <th className="num" scope="col" title="Position among all images by score (1 = highest score)">Rank</th>
                  <th scope="col">Image</th>
                  {categories.length > 0 && <th scope="col">Category</th>}
                  <th className="num" scope="col">Score</th>
                  <th scope="col">Real class</th>
                  <th scope="col">Model classification</th>
                  <th scope="col">Result</th>
                </tr>
              </thead>
              <tbody>
                {slice.map(({ item, rank }) => (
                  <tr key={item.id}>
                    <td className="num"><strong>{rank}</strong></td>
                    <td className="cell-wrap">{item.image}</td>
                    {categories.length > 0 && <td>{item.category ?? ""}</td>}
                    <td className="num">{formatNumber(item.score, 5)}</td>
                    <td><Badge value={item.ground_truth} /></td>
                    <td><Badge value={item.decision} /></td>
                    <td>{item.correct ? <span className="badge b-ok">Correct</span>
                      : <span className="badge b-warn">{item.ground_truth === "bad" ? "Missed anomaly" : "False alarm"}</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager paging={paging} sizes={[25, 50, 100, 200]} />
        </>
      )}
    </Modal>
  );
}
