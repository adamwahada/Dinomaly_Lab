import type { GpuProcess, GpuReport } from "../api/types";
import { formatDate } from "../lib/format";

/** One row per dataset being trained/evaluated (the largest process), others as they are. */
function gpuWork(processes: GpuProcess[]): GpuProcess[] {
  const grouped: GpuProcess[] = [];
  const indexByDataset = new Map<string, number>();
  processes.forEach((item) => {
    if (!item.dataset) {
      grouped.push(item);
      return;
    }
    const key = `${item.activity || "training"}|${item.dataset_path || item.dataset}`;
    const existing = indexByDataset.get(key);
    if (existing === undefined) {
      indexByDataset.set(key, grouped.length);
      grouped.push(item);
    } else if (item.memory_mib > grouped[existing].memory_mib) {
      grouped[existing] = item;
    }
  });
  return grouped;
}

function duration(seconds: number): string {
  if (seconds >= 86400) return `${Math.floor(seconds / 86400)} d ${Math.floor((seconds % 86400) / 3600)} h`;
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`;
  return `${Math.max(1, Math.floor(seconds / 60))} min`;
}

function ProcessLine({ item }: { item: GpuProcess }) {
  const memory = `${item.memory_mib} MiB VRAM`;
  if (!item.dataset) {
    // Not one of this platform's jobs: say what it is (its service, the program and how long it has run), not only a pid.
    const running = item.running_for_s !== undefined ? ` · running ${duration(item.running_for_s)}` : "";
    return (
      <li>
        <strong>{item.owner ? `${item.owner} (outside this platform)` : `${item.name} (outside this platform)`}</strong>
        <br />
        <span className="meta">{`${item.command || item.name} · pid ${item.pid}${running} · ${memory}`}</span>
      </li>
    );
  }
  const action = item.activity === "evaluation" ? "Evaluating" : "Training";
  const path = item.dataset_path && item.dataset_path !== item.dataset ? `${item.dataset_path} · ${memory}` : memory;
  return (
    <li>
      <strong>{`${action} ${item.dataset}`}</strong>
      <br />
      <span className="meta">{path}</span>
    </li>
  );
}

export function GpuSummary({ report, error }: { report: GpuReport | null; error?: string }) {
  if (error) return <>{error}</>;
  if (!report) return <>Checking the GPU…</>;
  const gpu = report.gpus[0];
  if (!gpu) return <p>No GPU was found.</p>;
  const used = Math.round((100 * gpu.memory_used_mib) / gpu.memory_total_mib);
  return (
    <>
      <strong>{gpu.name}</strong>
      <p>GPU use {gpu.utilization_percent}%</p>
      <p>VRAM {gpu.memory_used_mib} / {gpu.memory_total_mib} MiB</p>
      <div className="gpu-meter" role="meter" aria-label="VRAM in use" aria-valuenow={used} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${used}%` }} />
      </div>
      <p className="meta">Read from nvidia-smi{report.sampled_at ? ` at ${formatDate(report.sampled_at)}` : ""}.</p>
      <ul>
        {report.processes.length
          ? gpuWork(report.processes).map((item) => <ProcessLine key={item.pid} item={item} />)
          : <li>No compute process is using the GPU.</li>}
      </ul>
    </>
  );
}
