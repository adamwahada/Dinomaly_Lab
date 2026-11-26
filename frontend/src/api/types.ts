// Response shapes of the backend API (see tests/backend/*_contract.py).

/** A signed-in account. The e-mail is the login; `name` is what other people see. */
export interface User {
  id: number;
  email: string;
  name: string;
  isAdmin: boolean;
  isActive: boolean;
  mustChangePassword: boolean;
  createdAt: string | null;
  lastLoginAt: string | null;
}

/** An account as the administrator sees it in the Users page. */
export interface AdminUser extends User {
  createdBy: number | null;
}

/** One sign-in of the current account (My account page). */
export interface LoginSessionInfo {
  id: number;
  createdAt: string;
  lastSeenAt: string;
  expiresAt: string;
  persistent: boolean;
  userAgent: string | null;
  ip: string | null;
  current: boolean;
}

/** Who started a job or tagged a session, as stored with it. Older records
 * hold the former username in `username`; newer ones the e-mail. */
export interface Attribution {
  username: string;
  fullName: string;
}

export interface BackboneFamily {
  label: string;
  patch: number;
  pattern: string;
}

export interface TrainingDefaults {
  family: string;
  size: string;
  total_iters: number;
  batch_size: number;
  image_size: number;
  crop_size: number;
  dropout: number;
  loose_ratio: number;
  seed: number;
  workers: number;
  lc: number;
  input_mode: string;
}

export interface DefaultsResponse {
  defaults: TrainingDefaults;
  families: Record<string, BackboneFamily>;
  sizes: string[];
  input_modes: string[];
  dataset_root: string | null;
  checkpoint_root: string | null;
}

export interface GpuDevice {
  name: string;
  memory_used_mib: number;
  memory_total_mib: number;
  utilization_percent: number;
  memory_free_mib?: number;
}

export interface GpuProcess {
  pid: number;
  name: string;
  memory_mib: number;
  dataset?: string;
  dataset_path?: string;
  activity?: "training" | "evaluation";
  /** For a process that is not a platform job: the program and arguments, its service or container, seconds running. */
  command?: string;
  owner?: string;
  running_for_s?: number;
  owned_by_dashboard?: boolean;
}

export interface Readiness {
  ready: boolean;
  reason: string;
  free_mib: number | null;
  required_mib: number;
  blockers: GpuProcess[];
  gpus: GpuDevice[];
}

export interface GpuReport {
  gpus: GpuDevice[];
  processes: GpuProcess[];
  busy: boolean;
  source: string;
  sampled_at: string;
  readiness: Readiness;
}

/** One category of a multi-class dataset: a folder with its own train/good, test/good and test/bad. */
export interface CategoryCounts {
  name: string;
  train_good: number;
  test_good: number;
  test_bad: number;
  masks: number;
}

export interface ReadyDataset {
  path: string;
  relative: string;
  name: string;
  train_good: number;
  test_good: number;
  test_bad: number;
  masks: number;
  /** Empty for a plain dataset; a multi-class one lists its categories (the numbers above add them up). */
  categories?: CategoryCounts[];
}

export interface Progress {
  iteration: number;
  total: number;
  loss?: number | null;
  percent: number;
}

export type RunConfig = Record<string, unknown> & {
  dataset_path?: string;
  total_iters?: number;
  checkpoint_name?: string;
};

export interface TrainingJob {
  status: string;
  pid: number | null;
  experiment_dir: string | null;
  log_path: string | null;
  progress_path: string | null;
  checkpoint_copy: string | null;
  checkpoint_name: string | null;
  checkpoint_saved?: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  config: RunConfig;
  created_by: Attribution | null;
  queue_job_id: string | null;
  project: ProjectRef | null;
  progress: Progress | null;
  log_tail: string;
}

export interface QueueJob {
  id: string;
  project: ProjectRef | null;
  status: "waiting" | "frozen";
  created_at: string;
  created_by: Attribution | Record<string, never>;
  dataset_path: string;
  dataset: string;
  backbone: string;
  family: string;
  size: string;
  requested_checkpoint_name: string;
  checkpoint_name: string;
  total_iters: number;
  batch_size: number;
  image_size: number;
  crop_size: number;
  lc: number;
  input_mode: string;
  dropout: number;
  loose_ratio: number;
  seed: number;
  workers: number;
  config: RunConfig;
}

export interface ActiveJob {
  status: string;
  started_at: string | null;
  experiment_dir: string | null;
  checkpoint_name: string | null;
  dataset_path: string;
  dataset: string;
  backbone: string;
  created_by: Attribution | null;
  queue_job_id: string | null;
  project: ProjectRef | null;
  progress: Progress | null;
  config: RunConfig;
}

export interface QueueSnapshot {
  frozen: boolean;
  updated_at: string;
  jobs: QueueJob[];
  active: ActiveJob | null;
  readiness: Readiness;
}

export interface JobResponse {
  job: TrainingJob | null;
  queue: QueueSnapshot;
}

export interface TrainResponse {
  queued: string | null;
  started: boolean;
  job: TrainingJob | null;
  queue_job: QueueJob | null;
  queue: QueueSnapshot;
}

/** ready: train/good has images; needs_split: separate good and bad folders to split; other: neither. */
export type DatasetState = "ready" | "needs_split" | "other";

export interface FolderEntry {
  name: string;
  images: number;
  relative: string;
  state: DatasetState;
  /** How a ready dataset is split, and the good/anomaly images of one that still needs a split. */
  train_good: number;
  test_good: number;
  test_bad: number;
  masks: number;
  categories?: CategoryCounts[];
  source_good: number;
  source_bad: number;
  /** When the folder last got its content (UTC, ISO): an upload, a split, a clone or a conversion sets it when it finishes. */
  modified_at: string;
  /** Set for a clone made to experiment on: the dataset it was copied from and the colour conversion it was given. */
  clone: { from: string; converted_to: ColorMode | null } | null;
  /** The colours of the images: plain RGB, or what a conversion made of them (here or with the terminal commands). */
  color_mode: DatasetColorMode;
}

export type ColorMode = "hsv" | "hs" | "lab_a" | "hue";
export type DatasetColorMode = "rgb" | ColorMode;

export interface UploadedDataset {
  name: string;
  state: DatasetState;
  images: number;
  bytes: number;
  counts?: { train_good?: number; test_good?: number; test_bad?: number; masks?: number; good?: number; bad?: number };
  nested_ready?: string[];
}

export interface DatasetImage {
  name: string;
  relative: string;
  mask_relative?: string;
  overlay?: boolean;
}

/** A group of images inside a dataset (or a category of it). */
export type ImageGroup = "train/good" | "test/good" | "test/bad";

/** What can be done to the images of the folder shown: set only when the listing is exactly one image group of a ready dataset. */
export interface ImageEdit {
  dataset: string;
  category: string | null;
  group: ImageGroup;
  /** The other groups an image can be moved to. */
  targets: ImageGroup[];
  /** Items in the dataset's deleted box. */
  trash: number;
}

export interface ImageSkip { relative: string; reason: string }
export interface MovedImage { relative: string; name: string; from: string; to: string; mask: "kept" | "removed" | "none" }
export interface MoveResult { ok: boolean; moved: MovedImage[]; skipped: ImageSkip[] }
export interface TrashedImage { relative: string; name: string; trash_id: string; from: string; mask: boolean }
export interface DeleteImagesResult { ok: boolean; trashed: TrashedImage[]; skipped: ImageSkip[] }

export interface TrashEntry {
  id: string;
  name: string;
  category: string | null;
  from: string;
  has_mask: boolean;
  trashed_by: string;
  trashed_at: string;
  bytes: number;
  /** A ready-to-use URL of the preview (webp). */
  preview: string;
}
export interface TrashListing { dataset: string; entries: TrashEntry[]; total_bytes: number }
export interface RestoreResult { ok: boolean; restored: string[]; skipped: { id: string; reason: string }[] }
export interface PurgeResult { ok: boolean; purged: number; files: number; bytes: number }

export type ImageEventAction = "moved" | "deleted" | "restored" | "purged";
export interface ImageEvent {
  id: number;
  action: ImageEventAction;
  image: string;
  category: string | null;
  from: string | null;
  to: string | null;
  mask_note: string | null;
  user: string;
  at: string;
}
export interface ImageHistory { total: number; events: ImageEvent[] }

export interface DatasetSummary {
  dataset_root: string;
  train_good: number;
  test_good: number;
  test_bad: number;
  ground_truth_bad: number;
  categories?: Record<string, { train_good: number; test_good: number; test_bad: number; ground_truth_bad: number }>;
}

export interface BrowseListing {
  path: string;
  relative: string;
  parent: string | null;
  folders: FolderEntry[];
  summary: DatasetSummary | null;
  anomaly_review: { dataset_relative: string; count: number } | null;
  images: DatasetImage[];
  image_total: number;
  image_kind: "images" | "anomaly" | "anomaly_zones";
  ready: boolean;
  inside_ready: string | null;
  can_split: boolean;
  needs_choice: boolean;
  good_folder: string | null;
  bad_folder: string | null;
  image_folders: string[];
  /** Editing the images of this folder (move, delete); absent or null when it is not one image group of a ready dataset. */
  image_edit?: ImageEdit | null;
}

export interface SplitResult {
  source: string;
  destination: string;
  good_folder: string;
  bad_folder: string;
  seed: number;
  train_percent: number;
  counts: Record<"source_good" | "source_bad" | "train_good" | "test_good" | "test_bad" | "ground_truth_bad", number>;
}

export interface SessionRecord {
  name: string;
  status: string;
  dataset: string;
  dataset_path: string;
  backbone: string;
  total_iters: number | null;
  iteration: number;
  final_loss: number | null;
  created_at: string;
  finished_at: string;
  checkpoint_name: string;
  experiment_weights: boolean;
  experiment_weights_bytes: number;
  checkpoints_page: boolean;
  note: string;
  created_by: Attribution | null;
  tags: string[];
}

export interface SessionDetail extends SessionRecord {
  experiment_dir: string;
  image_size: number | null;
  crop_size: number | null;
  batch_size: number | null;
  lc: number;
  log_tail: string;
}

export interface TagsResponse {
  name: string;
  tags: string[];
  updated_at: string | null;
  updated_by: Attribution | null;
}

export interface CheckpointEntry {
  name: string;
  size_bytes: number;
  modified_at: string;
  backbone: string | null;
  dataset_name: string | null;
  /** Put away: it stays on disk and is left out of the default list. */
  archived: boolean;
  archived_at: string | null;
  /** False while the file is still changing (being saved): not offered for download yet. */
  ready: boolean;
  /** Saved evaluations, and finished visualisations, of this checkpoint. */
  evaluation_count: number;
  visualization_count: number;
}

export interface EvaluationJob {
  status: string;
  /** "evaluation" (metrics) or "visualization" (heatmap / box pictures); they share the one GPU slot. */
  kind?: "evaluation" | "visualization";
  pid: number | null;
  checkpoint: string;
  checkpoint_name: string;
  dataset_path: string;
  output_dir: string;
  log_path: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  metrics: Record<string, unknown> | null;
  project: ProjectRef | null;
  log_tail: string;
}

export type VisualizationMode = "heatmap" | "boxes";

/** The four cases of a classification: good classified good (tn), good classified anomalous (fp), anomaly classified good
 * (fn), anomaly classified anomalous (tp). */
export interface Confusion { tn: number; fp: number; fn: number; tp: number; total: number }

export interface VisualizationSummary {
  run: string;
  mode: VisualizationMode;
  dataset: string;
  dataset_path: string | null;
  /** One threshold for a plain dataset; empty for a multi-class one (see `thresholds`). */
  threshold: number | null;
  threshold_source: string;
  /** The threshold of each category (category null: the whole dataset). */
  thresholds?: { category: string | null; value: number; source: string }[];
  /** The confusion matrix over every test image: of the whole dataset, and of each category. */
  matrix?: { all: Confusion; categories: Record<string, Confusion> };
  /** The matrix was worked out from the saved per-image results (an older run did not store it). */
  matrix_from_records?: boolean;
  samples: number;
  rendered: number;
  limit: number | null;
  counts: { true_bad: number; missed_bad: number; true_good: number; false_alarm: number };
  categories: string[];
  input_mode: string | null;
  created_at_utc: string | null;
  /** The post-processing the map went through before scoring and drawing (null: none), and what it did. */
  postprocess?: { label?: string } | null;
  postprocess_summary?: Record<string, number | null> | null;
}

/** One image of a visualisation: where it sits in the dataset, what it really is, what the model said. */
export interface VisualizationRecord {
  id: number;
  image: string;
  category: string | null;
  folder: string;
  label: number;
  ground_truth: "good" | "bad";
  decision: "good" | "bad";
  /** The threshold this image was decided with (its category's, in a multi-class dataset). */
  threshold?: number;
  score: number;
  correct: boolean;
  panel: string;
  box: [number, number, number, number] | null;
  size: [number, number];
}

export interface SavedEvaluation {
  label: string;
  /** The platform's evaluation folder (evaluation_vN): present when it can be deleted. */
  run?: string;
  created_at_utc: string | null;
  dataset_path: string | null;
  metrics: Record<string, unknown>;
}

export interface CheckpointDetail {
  name: string;
  path: string;
  size_bytes: number;
  modified_at: string;
  dataset: {
    recorded_path: string | null;
    path: string | null;
    relative: string | null;
    available: boolean;
    train_good?: number | null;
    test_good?: number | null;
    test_bad?: number | null;
    ground_truth_bad?: number | null;
  };
  training: Record<string, unknown> & { experiment_exists?: boolean };
  evaluations: SavedEvaluation[];
  evaluation_job: EvaluationJob | null;
  training_active: boolean;
}

export interface EvaluationStatus {
  job: EvaluationJob | null;
  training_active: boolean;
}

export type RecordStatus = "active" | "archived";

/** Who created a client or project. */
export interface Creator {
  id: number;
  name: string;
  email: string;
}

/** A customer; its projects own every dataset, checkpoint, experiment and run. */
export interface Client {
  id: number;
  name: string;
  /** Folder under the data root, fixed at creation. */
  slug: string;
  description: string;
  status: RecordStatus;
  createdBy: Creator | null;
  createdAt: string;
  updatedAt: string;
  metadata: Record<string, unknown>;
  projectCount: number;
  activeProjectCount: number;
}

export interface ProjectCounts {
  datasets: number;
  checkpoints: number;
  sessions: number;
  runs: number;
  evaluations: number;
  tags: number;
}

export interface Project {
  id: number;
  clientId: number;
  clientName: string;
  clientStatus: RecordStatus;
  name: string;
  slug: string;
  description: string;
  status: RecordStatus;
  /** Active project of an active client: new datasets, runs and evaluations are allowed. */
  acceptsNewAssets: boolean;
  createdBy: Creator | null;
  createdAt: string;
  updatedAt: string;
  metadata: Record<string, unknown>;
  storagePath: string;
  counts: ProjectCounts;
}

export interface ClientDetail extends Client {
  projects: Project[];
}

/** The owning project, as embedded in job and listing responses. */
export interface ProjectRef {
  id: number;
  name: string;
  client_id: number;
  client_name: string;
}

export interface RunRecord extends Omit<QueueJob, "status"> {
  status: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  experiment_dir: string | null;
  checkpoint_saved: string | null;
}

export interface EvaluationRecord {
  id: number;
  project: ProjectRef | null;
  status: string;
  checkpoint_name: string;
  dataset_path: string;
  output_dir: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  metrics: Record<string, unknown> | null;
}

export interface RunHistory {
  runs: RunRecord[];
  evaluations: EvaluationRecord[];
}

/** What an administrator can take away from one account: whole clients, or single projects. */
export interface AccessMatrix {
  clients: {
    id: number;
    name: string;
    status: RecordStatus;
    denied: boolean;
    projects: { id: number; name: string; status: RecordStatus; denied: boolean }[];
  }[];
}

/** What a delete reports: how much was removed. */
export interface DeleteResult {
  ok: boolean;
  deleted?: string | number;
  files?: number;
  bytes?: number;
}
