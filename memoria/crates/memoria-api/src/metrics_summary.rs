//! Metrics rollup + refresh system for multi-db mode.
//!
//! Implements the two-layer model from `docs/metrics-rollup-refresh-design.md`:
//!
//! 1. **State table** (`mem_metrics_user_state`): tracks per-user refresh state
//!    with `dirty_mask + version` semantics so writes only mark dirty and the
//!    worker avoids clearing bits when writes race with refresh.
//!
//! 2. **Rollup table** (`mem_metrics_user_rollups`): stores all low-cardinality
//!    business metrics as `(user_id, family, bucket, value)` tuples, avoiding
//!    per-family tables and per-metric columns.
//!
//! Key invariants:
//! - The write path (`mark_user_dirty`) serializes per-user state updates via
//!   `mem_user_registry`, OR-merges the pending mask, and rewrites all matching
//!   rows to one logical `change_version`.
//! - The worker claims a bounded batch of user keys, computes only the families
//!   indicated by the mask, and commits each user's rollups and state under
//!   the active lease. A newer dirty version keeps its pending work.
//! - Connection pools are treated as precious: claim/flush are short
//!   transactions on the shared pool; user-DB reads use bounded concurrency
//!   on the global user pool.
//!
//! ## Bootstrap (direct cutover)
//!
//! After switching to multi-db mode, pre-existing active users may have no
//! state row because `mark_user_dirty()` is only called on writes.  The
//! worker calls [`MetricsSummaryManager::bootstrap_missing_users`] on a slower
//! cadence, seeding up to [`BOOTSTRAP_BATCH_SIZE`] users per pass with
//! `pending_mask = FULL`.  This converges `missing_users_total → 0` without
//! requiring user writes and without heavy fan-out on startup.
//!
//! ## Error health semantics
//!
//! `last_error_kind` / `last_error_at` represent the **most recent
//! outstanding** refresh error.  A successful refresh clears both fields,
//! so `/metrics` reports only users with currently-failing refreshes.
//! Error queries are scoped to active users via `mem_user_registry`.

use crate::state::CachedMetrics;
use chrono::{NaiveDateTime, Utc};
use memoria_core::{MemoriaError, MemoryType, FEEDBACK_SIGNALS};
use memoria_service::MemoryService;
use memoria_storage::{router::ActiveUserStoreError, PoolHealthLevel, SqlMemoryStore};
use queue::{FailureRecord, Publication, Renewal, MAX_STATE_ROWS_PER_USER};
use sqlx::{MySqlPool, Row};
use std::{
    collections::BTreeMap,
    future::Future,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tokio::sync::{watch, RwLock};
use tracing::{info, warn};

mod queue;

// ── Configuration bounds ──────────────────────────────────────────────────────

const REFRESH_INTERVAL_MAX_SECS: u64 = 60;
const REFRESH_DEBOUNCE_MAX_MILLIS: u64 = 30_000;
const BATCH_SIZE_MAX: u32 = 512;
const MAX_CONCURRENCY_MAX: usize = 32;
const COMPUTE_TIMEOUT_DEFAULT_SECS: u64 = 300;
const COMPUTE_TIMEOUT_MAX_SECS: u64 = 900;
const BOOTSTRAP_INTERVAL: Duration = Duration::from_secs(30);
/// Maximum rows per bulk INSERT chunk when flushing rollups.
const ROLLUP_FLUSH_CHUNK_ROWS: usize = 500;
/// Maximum users seeded per bootstrap pass to avoid fan-out on startup.
const BOOTSTRAP_BATCH_SIZE: usize = 50;
const DISTINCT_STATE_USERS_SUBQUERY: &str =
    r#"SELECT user_id FROM mem_metrics_user_state GROUP BY user_id"#;
const DEDUPED_STATE_SUBQUERY: &str = r#"SELECT
           user_id,
           COALESCE(CAST(BIT_OR(pending_mask) AS UNSIGNED), 0) AS pending_mask,
           MAX(CASE WHEN has_pending = 1 OR pending_mask <> 0 THEN 1 ELSE 0 END) AS has_pending,
           COUNT(*) AS physical_rows,
           MAX(refreshed_at) AS refreshed_at
       FROM mem_metrics_user_state
       GROUP BY user_id"#;
const LATEST_ERROR_STATE_SUBQUERY: &str = r#"SELECT
           s.user_id,
           MAX(s.last_error_kind) AS last_error_kind,
           MAX(s.last_error_at) AS last_error_at
       FROM mem_metrics_user_state s
       INNER JOIN (
           SELECT user_id, MAX(last_error_at) AS last_error_at
           FROM mem_metrics_user_state
           WHERE last_error_kind IS NOT NULL AND last_error_at IS NOT NULL
           GROUP BY user_id
       ) latest
         ON latest.user_id = s.user_id
        AND latest.last_error_at = s.last_error_at
       WHERE s.last_error_kind IS NOT NULL AND s.last_error_at IS NOT NULL
       GROUP BY s.user_id"#;
const MARK_USER_DIRTY_INSERT_SQL: &str = r#"INSERT INTO mem_metrics_user_state (
               user_id, pending_mask, has_pending, change_version,
               next_eligible_at, updated_at
           ) VALUES (?, ?, 1, 1, ?, ?)"#;
const MARK_USER_DIRTY_AGGREGATE_SQL: &str = r#"SELECT
               COALESCE(CAST(BIT_OR(pending_mask) AS UNSIGNED), 0) AS merged_pending_mask,
               COALESCE(MAX(change_version), 0) AS max_change_version,
               COUNT(*) AS row_count
           FROM mem_metrics_user_state
           WHERE user_id = ?"#;
// Give MatrixOne's CASE a microsecond-precision parameter. Otherwise a
// prepared update can truncate a retry timestamp even on the other branch.
const MARK_USER_DIRTY_UPDATE_SQL: &str = r#"UPDATE mem_metrics_user_state SET
               pending_mask = ?,
               has_pending = 1,
               change_version = ?,
               next_eligible_at = CASE WHEN last_error_at IS NULL THEN CAST(? AS DATETIME(6))
                                       ELSE next_eligible_at END,
               updated_at = ?
           WHERE user_id = ?"#;

// ── Dirty mask ────────────────────────────────────────────────────────────────

/// Bitmask indicating which metric families need refresh for a user.
///
/// Each bit maps to one or more families in the [`FAMILY_REGISTRY`].
/// The write path OR-merges the mask; the worker reads it to decide which
/// families to recompute.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DirtyMask(pub u64);

impl DirtyMask {
    pub const MEMORY: Self = Self(1 << 0);
    pub const FEEDBACK: Self = Self(1 << 1);
    pub const GRAPH: Self = Self(1 << 2);
    pub const SNAPSHOT: Self = Self(1 << 3);
    pub const BRANCH: Self = Self(1 << 4);
    pub const FULL: Self = Self((1 << 6) - 1); // bits 0..5

    pub fn contains(self, other: Self) -> bool {
        self.0 & other.0 == other.0
    }

    pub fn is_empty(self) -> bool {
        self.0 == 0
    }
}

impl std::ops::BitOr for DirtyMask {
    type Output = Self;
    fn bitor(self, rhs: Self) -> Self {
        Self(self.0 | rhs.0)
    }
}

// ── Family registry ───────────────────────────────────────────────────────────

/// A metric family that can be materialized into the rollup table.
///
/// Each entry centralizes **all** metadata for the family:
/// 1. dirty trigger bit
/// 2. how it is recomputed (via [`compute_family_for_user`])
/// 3. whether it is labelled, and if so, the legal bucket set
/// 4. how it renders to Prometheus (metric name, help, type, label key)
///
/// This is the single source of truth for family semantics.  Adding a new
/// business metric means adding an entry here and implementing its
/// computation in [`compute_family_for_user`].
#[derive(Debug, Clone, Copy)]
struct FamilyDef {
    /// Key stored in the `family` column of `mem_metrics_user_rollups`.
    family: &'static str,
    /// Which dirty bit triggers recomputation of this family.
    trigger: DirtyMask,
    /// Whether this family produces labelled buckets (true) or a single
    /// `__total__` scalar (false).
    is_labelled: bool,

    // ── Prometheus rendering metadata ────────────────────────────────
    /// Prometheus metric name (e.g. `memoria_memories_total`).
    prom_name: &'static str,
    /// HELP text emitted once per unique `prom_name`.
    prom_help: &'static str,
    /// Prometheus TYPE (`gauge` or `counter`).
    prom_type: &'static str,
    /// Label key for labelled families and scalar families rendered under
    /// a shared labelled metric (e.g. `"type"` for `memoria_memories_total`).
    label_name: Option<&'static str>,
    /// For scalar families rendered as a label value under a shared
    /// labelled metric (e.g. `memory_total` renders as `{type="all"}`).
    scalar_label_value: Option<&'static str>,
    /// Whether to add `total_users` to the rendered value
    /// (e.g. `branches_extra_total` → `memoria_branches_total`).
    add_total_users: bool,

    // ── Bucket validation ────────────────────────────────────────────
    /// For labelled families: the set of legal bucket values.
    /// `None` for scalar families.  Unknown buckets are silently
    /// dropped during rendering to prevent cardinality blowup.
    legal_buckets: Option<&'static [&'static str]>,
}

/// Authoritative list of all rollup families.
///
/// The ordering within the same `prom_name` matters: labelled entries
/// should come before scalar-label entries so the Prometheus output
/// emits per-bucket lines before the aggregate "all" line.
static FAMILY_REGISTRY: &[FamilyDef] = &[
    FamilyDef {
        family: "memory_type",
        trigger: DirtyMask::MEMORY,
        is_labelled: true,
        prom_name: "memoria_memories_total",
        prom_help: "Active memories by type.",
        prom_type: "gauge",
        label_name: Some("type"),
        scalar_label_value: None,
        add_total_users: false,
        legal_buckets: Some(MemoryType::ALL_NAMES),
    },
    FamilyDef {
        family: "memory_total",
        trigger: DirtyMask::MEMORY,
        is_labelled: false,
        prom_name: "memoria_memories_total",
        prom_help: "Active memories by type.",
        prom_type: "gauge",
        label_name: Some("type"),
        scalar_label_value: Some("all"),
        add_total_users: false,
        legal_buckets: None,
    },
    FamilyDef {
        family: "feedback_signal",
        trigger: DirtyMask::FEEDBACK,
        is_labelled: true,
        prom_name: "memoria_feedback_total",
        prom_help: "Feedback signals by type.",
        prom_type: "counter",
        label_name: Some("signal"),
        scalar_label_value: None,
        add_total_users: false,
        legal_buckets: Some(FEEDBACK_SIGNALS),
    },
    FamilyDef {
        family: "graph_nodes_total",
        trigger: DirtyMask::GRAPH,
        is_labelled: false,
        prom_name: "memoria_graph_nodes_total",
        prom_help: "Entity graph nodes.",
        prom_type: "gauge",
        label_name: None,
        scalar_label_value: None,
        add_total_users: false,
        legal_buckets: None,
    },
    FamilyDef {
        family: "graph_edges_total",
        trigger: DirtyMask::GRAPH,
        is_labelled: false,
        prom_name: "memoria_graph_edges_total",
        prom_help: "Entity graph edges.",
        prom_type: "gauge",
        label_name: None,
        scalar_label_value: None,
        add_total_users: false,
        legal_buckets: None,
    },
    FamilyDef {
        family: "snapshots_total",
        trigger: DirtyMask::SNAPSHOT,
        is_labelled: false,
        prom_name: "memoria_snapshots_total",
        prom_help: "Snapshots.",
        prom_type: "gauge",
        label_name: None,
        scalar_label_value: None,
        add_total_users: false,
        legal_buckets: None,
    },
    FamilyDef {
        family: "branches_extra_total",
        trigger: DirtyMask::BRANCH,
        is_labelled: false,
        prom_name: "memoria_branches_total",
        prom_help: "Active branches.",
        prom_type: "gauge",
        label_name: None,
        scalar_label_value: None,
        add_total_users: true,
        legal_buckets: None,
    },
];

const TOTAL_BUCKET: &str = "__total__";

// ── Registry-driven rendering ─────────────────────────────────────────────────

/// Render all business metrics from rollup data, driven entirely by the
/// family registry.  This is the single rendering path used by both the
/// rollup-backed (multi-db) and live-fallback (single-db) code paths.
///
/// The caller provides:
/// - `scalar_totals`: family → aggregated value for scalar families
/// - `labelled_totals`: family → (bucket → aggregated value) for labelled families
/// - `total_users`: user count (rendered as `memoria_users_total` and used
///   for the `branches_extra_total → memoria_branches_total` adjustment)
pub fn render_business_metrics(out: &mut String, metrics: &GlobalSummaryMetrics) {
    // memoria_users_total is not a rollup family; render it first.
    out.push_str("# HELP memoria_users_total Active users.\n");
    out.push_str("# TYPE memoria_users_total gauge\n");
    out.push_str(&format!("memoria_users_total {}\n", metrics.total_users));

    let mut emitted_help: std::collections::HashSet<&str> = std::collections::HashSet::new();

    for fam in FAMILY_REGISTRY {
        // Emit HELP + TYPE once per unique prom_name.
        if emitted_help.insert(fam.prom_name) {
            out.push_str(&format!("# HELP {} {}\n", fam.prom_name, fam.prom_help));
            out.push_str(&format!("# TYPE {} {}\n", fam.prom_name, fam.prom_type));
        }

        if fam.is_labelled {
            let label_key = fam.label_name.unwrap_or("bucket");
            if let Some(buckets) = metrics.labelled_totals.get(fam.family) {
                for (bucket, value) in buckets {
                    // Validate bucket against legal set if defined.
                    if let Some(legal) = fam.legal_buckets {
                        if !legal.contains(&bucket.as_str()) {
                            continue;
                        }
                    }
                    out.push_str(&format!(
                        "{prom}{{{label_key}=\"{bucket}\"}} {value}\n",
                        prom = fam.prom_name
                    ));
                }
            }
        } else if let Some(label_val) = fam.scalar_label_value {
            // Scalar rendered as a label value of a shared metric.
            let value = metrics.scalar_totals.get(fam.family).copied().unwrap_or(0);
            let label_key = fam.label_name.unwrap_or("bucket");
            out.push_str(&format!(
                "{prom}{{{label_key}=\"{label_val}\"}} {value}\n",
                prom = fam.prom_name
            ));
        } else {
            // Plain scalar.
            let mut value = metrics.scalar_totals.get(fam.family).copied().unwrap_or(0);
            if fam.add_total_users {
                value += metrics.total_users;
            }
            out.push_str(&format!("{} {}\n", fam.prom_name, value));
        }
    }
}

/// Render summary error health metrics from the state table.
///
/// These metrics reflect **outstanding** refresh errors, not lifetime history.
/// `last_error_kind` / `last_error_at` are cleared on successful refresh
/// (see [`MetricsSummaryManager::flush_state`]), so only users whose most
/// recent refresh attempt failed will appear here.  Queries are scoped to
/// active users via `mem_user_registry`.
pub fn render_error_health_metrics(out: &mut String, metrics: &GlobalSummaryMetrics) {
    // Users with outstanding errors by kind
    out.push_str("# HELP memoria_metrics_summary_errors_by_kind Users with outstanding refresh errors by error kind.\n");
    out.push_str("# TYPE memoria_metrics_summary_errors_by_kind gauge\n");
    if metrics.error_counts_by_kind.is_empty() {
        out.push_str("memoria_metrics_summary_errors_by_kind{kind=\"none\"} 0\n");
    } else {
        for (kind, cnt) in &metrics.error_counts_by_kind {
            out.push_str(&format!(
                "memoria_metrics_summary_errors_by_kind{{kind=\"{kind}\"}} {cnt}\n"
            ));
        }
    }

    // Total users with errors
    out.push_str("# HELP memoria_metrics_summary_users_with_errors Total users with outstanding refresh errors.\n");
    out.push_str("# TYPE memoria_metrics_summary_users_with_errors gauge\n");
    out.push_str(&format!(
        "memoria_metrics_summary_users_with_errors {}\n",
        metrics.users_with_errors
    ));

    // Newest error age
    out.push_str("# HELP memoria_metrics_summary_newest_error_age_seconds Age of the most recent refresh error.\n");
    out.push_str("# TYPE memoria_metrics_summary_newest_error_age_seconds gauge\n");
    out.push_str(&format!(
        "memoria_metrics_summary_newest_error_age_seconds {}\n",
        metrics.newest_error_age_secs.unwrap_or(0)
    ));
}

// ── Public metrics types ──────────────────────────────────────────────────────

#[derive(Debug, Default, Clone)]
pub struct SummaryRefreshStats {
    pub inflight_users: u64,
    pub failures_total: u64,
    pub last_duration_secs: f64,
    pub last_success_age_secs: Option<u64>,
    pub last_failure_age_secs: Option<u64>,
    pub effective_concurrency: u64,
    pub effective_batch_size: u64,
    pub pool_backoff_active: bool,
    pub claim_passes_total: u64,
    pub bootstrap_passes_total: u64,
    pub publication_attempts_total: u64,
    pub lost_claims_total: u64,
}

/// Aggregated global metrics read from the rollup + state tables.
/// Used by the `/metrics` endpoint in multi-db mode.
///
/// Business metrics are stored in generic maps keyed by family name
/// (matching [`FAMILY_REGISTRY`] entries) so that rendering is driven
/// entirely from the registry rather than ad-hoc field access.
#[derive(Debug, Default, Clone)]
pub struct GlobalSummaryMetrics {
    pub available: bool,
    pub total_users: i64,
    /// Scalar family totals: family name → aggregated value across all users.
    pub scalar_totals: BTreeMap<String, i64>,
    /// Labelled family breakdowns: family name → (bucket → aggregated value).
    pub labelled_totals: BTreeMap<String, BTreeMap<String, i64>>,
    // ── Summary health ──
    pub ready_users_total: i64,
    pub dirty_users_total: i64,
    pub missing_users_total: i64,
    pub oversized_users_total: i64,
    pub oldest_ready_refresh_age_secs: Option<i64>,
    // ── Error health (exposed via /metrics) ──
    pub error_counts_by_kind: BTreeMap<String, i64>,
    pub users_with_errors: i64,
    pub newest_error_age_secs: Option<i64>,
}

// ── Internal types ────────────────────────────────────────────────────────────

#[derive(Debug, Default)]
struct RefreshStats {
    inflight_users: AtomicU64,
    failures_total: AtomicU64,
    last_duration_ms: AtomicU64,
    last_success_epoch_secs: AtomicU64,
    last_failure_epoch_secs: AtomicU64,
    effective_concurrency: AtomicU64,
    effective_batch_size: AtomicU64,
    pool_backoff_active: AtomicU64,
    claim_passes_total: AtomicU64,
    bootstrap_passes_total: AtomicU64,
    publication_attempts_total: AtomicU64,
    lost_claims_total: AtomicU64,
}

/// A single rollup entry produced by computing a family for a user.
#[derive(Debug, Clone)]
struct RollupEntry {
    family: &'static str,
    bucket: String,
    value: i64,
}

/// A user claimed for refresh, with the snapshot of their state at claim time.
#[derive(Debug)]
struct ClaimedUser {
    user_id: String,
    claimed_version: u64,
    claimed_mask: u64,
    token: String,
    expires_at: NaiveDateTime,
}

#[derive(Debug)]
enum ComputeError {
    Shared(sqlx::Error),
    User(MemoriaError),
}

enum ComputeOutcome {
    Ready(Vec<RollupEntry>),
    Inactive,
    Lost,
    TimedOut,
}

fn refresh_families(mask: u64) -> impl Iterator<Item = &'static FamilyDef> {
    FAMILY_REGISTRY
        .iter()
        .filter(move |family| DirtyMask(mask).contains(family.trigger))
}

#[derive(Debug, Clone, Copy, Default)]
struct StateUpsertOutcome {
    inserted: bool,
    duplicate_rows_seen: u64,
}

// ── Manager ───────────────────────────────────────────────────────────────────

#[derive(Clone)]
pub struct MetricsSummaryManager {
    service: Arc<MemoryService>,
    shared_pool: MySqlPool,
    metrics_cache: Arc<RwLock<Option<CachedMetrics>>>,
    refresh_interval: Duration,
    refresh_debounce: Duration,
    compute_timeout: Duration,
    batch_size: usize,
    max_concurrency: usize,
    stats: Arc<RefreshStats>,
}

impl MetricsSummaryManager {
    pub fn new(
        service: Arc<MemoryService>,
        shared_pool: MySqlPool,
        metrics_cache: Arc<RwLock<Option<CachedMetrics>>>,
    ) -> Self {
        let refresh_interval = Duration::from_secs(
            std::env::var("MEMORIA_METRICS_SUMMARY_REFRESH_INTERVAL_SECS")
                .ok()
                .and_then(|s| s.parse::<u64>().ok())
                .unwrap_or(2)
                .clamp(1, REFRESH_INTERVAL_MAX_SECS),
        );
        let refresh_debounce = Duration::from_millis(
            std::env::var("MEMORIA_METRICS_SUMMARY_DEBOUNCE_MILLIS")
                .ok()
                .and_then(|s| s.parse::<u64>().ok())
                .unwrap_or(3_000)
                .clamp(0, REFRESH_DEBOUNCE_MAX_MILLIS),
        );
        let compute_timeout = Duration::from_secs(
            std::env::var("MEMORIA_METRICS_SUMMARY_COMPUTE_TIMEOUT_SECS")
                .ok()
                .and_then(|s| s.parse::<u64>().ok())
                .unwrap_or(COMPUTE_TIMEOUT_DEFAULT_SECS)
                .clamp(1, COMPUTE_TIMEOUT_MAX_SECS),
        );
        let batch_size = std::env::var("MEMORIA_METRICS_SUMMARY_BATCH_SIZE")
            .ok()
            .and_then(|s| s.parse::<u32>().ok())
            .unwrap_or(64)
            .clamp(1, BATCH_SIZE_MAX) as usize;
        let max_concurrency = std::env::var("MEMORIA_METRICS_SUMMARY_MAX_CONCURRENCY")
            .ok()
            .and_then(|s| s.parse::<usize>().ok())
            .unwrap_or(4)
            .clamp(1, MAX_CONCURRENCY_MAX);
        Self {
            service,
            shared_pool,
            metrics_cache,
            refresh_interval,
            refresh_debounce,
            compute_timeout,
            batch_size,
            max_concurrency,
            stats: Arc::new(RefreshStats::default()),
        }
    }

    // ── Schema ────────────────────────────────────────────────────────────

    pub async fn ensure_schema(&self) -> Result<(), MemoriaError> {
        sqlx::query(
            r#"CREATE TABLE IF NOT EXISTS mem_metrics_user_state (
                user_id                 VARCHAR(64) PRIMARY KEY,
                pending_mask            BIGINT UNSIGNED NOT NULL DEFAULT 0,
                has_pending             TINYINT(1)      NOT NULL DEFAULT 0,
                change_version          BIGINT UNSIGNED NOT NULL DEFAULT 0,
                next_eligible_at        DATETIME(6)     NOT NULL,
                last_refreshed_version  BIGINT UNSIGNED NOT NULL DEFAULT 0,
                refreshed_at            DATETIME(6)     DEFAULT NULL,
                claim_token             VARCHAR(64)     DEFAULT NULL,
                claim_expires_at        DATETIME(6)     DEFAULT NULL,
                last_error_kind         VARCHAR(32)     DEFAULT NULL,
                last_error_at           DATETIME(6)     DEFAULT NULL,
                updated_at              DATETIME(6)     NOT NULL,
                INDEX idx_claimable (has_pending, next_eligible_at),
                INDEX idx_claim_expiry (claim_expires_at)
            )"#,
        )
        .execute(&self.shared_pool)
        .await
        .map_err(db_err)?;

        sqlx::query(
            r#"CREATE TABLE IF NOT EXISTS mem_metrics_user_rollups (
                user_id            VARCHAR(64)      NOT NULL,
                family             VARCHAR(32)      NOT NULL,
                bucket             VARCHAR(64)      NOT NULL,
                value              BIGINT           NOT NULL,
                refreshed_version  BIGINT UNSIGNED  NOT NULL,
                updated_at         DATETIME(6)      NOT NULL,
                PRIMARY KEY (user_id, family, bucket),
                INDEX idx_family_bucket (family, bucket),
                INDEX idx_user_family (user_id, family)
            )"#,
        )
        .execute(&self.shared_pool)
        .await
        .map_err(db_err)?;

        info!("Metrics rollup schema ensured (mem_metrics_user_state + mem_metrics_user_rollups)");
        Ok(())
    }

    // ── Public API ────────────────────────────────────────────────────────

    pub fn refresh_stats(&self) -> SummaryRefreshStats {
        SummaryRefreshStats {
            inflight_users: self.stats.inflight_users.load(Ordering::Relaxed),
            failures_total: self.stats.failures_total.load(Ordering::Relaxed),
            last_duration_secs: self.stats.last_duration_ms.load(Ordering::Relaxed) as f64 / 1000.0,
            last_success_age_secs: age_from_epoch(
                self.stats.last_success_epoch_secs.load(Ordering::Relaxed),
            ),
            last_failure_age_secs: age_from_epoch(
                self.stats.last_failure_epoch_secs.load(Ordering::Relaxed),
            ),
            effective_concurrency: self.stats.effective_concurrency.load(Ordering::Relaxed),
            effective_batch_size: self.stats.effective_batch_size.load(Ordering::Relaxed),
            pool_backoff_active: self.stats.pool_backoff_active.load(Ordering::Relaxed) != 0,
            claim_passes_total: self.stats.claim_passes_total.load(Ordering::Relaxed),
            bootstrap_passes_total: self.stats.bootstrap_passes_total.load(Ordering::Relaxed),
            publication_attempts_total: self
                .stats
                .publication_attempts_total
                .load(Ordering::Relaxed),
            lost_claims_total: self.stats.lost_claims_total.load(Ordering::Relaxed),
        }
    }

    /// Mark a user dirty with the given mask.
    ///
    /// The update is serialized via `mem_user_registry` so MatrixOne does not
    /// see concurrent `ON DUPLICATE KEY UPDATE` races on the state table.  The
    /// mask is OR-merged with any existing pending_mask, all matching rows are
    /// rewritten to the same `change_version`, and `next_eligible_at` is set
    /// to `now + debounce` for coalescing.
    pub async fn mark_user_dirty(
        &self,
        user_id: &str,
        mask: DirtyMask,
    ) -> Result<(), MemoriaError> {
        if user_id.trim().is_empty() || mask.is_empty() {
            return Ok(());
        }
        let now = Utc::now().naive_utc();
        let eligible_at =
            now + chrono::Duration::milliseconds(self.refresh_debounce.as_millis() as i64);
        let outcome = self
            .upsert_user_state_locked(user_id, mask, eligible_at, now)
            .await?;
        if outcome.duplicate_rows_seen >= MAX_STATE_ROWS_PER_USER as u64 {
            warn!(
                duplicate_rows = outcome.duplicate_rows_seen,
                "metrics state row limit exceeded; skipping dirty update"
            );
        } else if outcome.duplicate_rows_seen > 0 {
            warn!(
                duplicate_rows = outcome.duplicate_rows_seen,
                "mem_metrics_user_state contains duplicate rows; using logical row semantics"
            );
        }
        Ok(())
    }

    /// Seed `mem_metrics_user_state` rows for active users that are in
    /// `mem_user_registry` but have no state row yet.
    ///
    /// This is the bootstrap path for direct cutover: after switching to
    /// multi-db mode, pre-existing active users may never call
    /// `mark_user_dirty()` if they produce no new writes.  Without a
    /// state row they would stay in the "missing" bucket forever.
    ///
    /// **Bounded**: at most [`BOOTSTRAP_BATCH_SIZE`] users are seeded per
    /// call to avoid fan-out pressure on the shared pool.  The worker
    /// calls this once per tick so convergence is gradual.
    ///
    /// Seeded rows get `pending_mask = FULL` and `has_pending = 1`, making
    /// them immediately claimable by the refresh worker so all families
    /// are computed on first refresh.  `next_eligible_at` is set to now
    /// (no debounce for bootstrap rows).
    ///
    /// Returns the number of users seeded (0 when fully converged).
    async fn bootstrap_missing_users(&self) -> Result<usize, MemoriaError> {
        let now = Utc::now().naive_utc();
        let bootstrap_sql = format!(
            r#"SELECT r.user_id
               FROM mem_user_registry r
               LEFT JOIN ({DISTINCT_STATE_USERS_SUBQUERY}) s ON s.user_id = r.user_id
               WHERE r.status = 'active' AND s.user_id IS NULL
               ORDER BY r.user_id
               LIMIT ?"#
        );
        let rows = sqlx::query(&bootstrap_sql)
            .bind(BOOTSTRAP_BATCH_SIZE as i64)
            .fetch_all(&self.shared_pool)
            .await
            .map_err(db_err)?;

        let mut seeded = 0usize;
        for row in rows {
            let user_id: String = row.try_get("user_id").map_err(db_err)?;
            let outcome = self
                .upsert_user_state_locked(&user_id, DirtyMask::FULL, now, now)
                .await?;
            if outcome.inserted {
                seeded += 1;
            }
        }
        if seeded > 0 {
            info!(
                seeded,
                "bootstrapped missing active users into metrics state"
            );
        }
        Ok(seeded)
    }

    /// Load aggregated global metrics from rollup + state tables.
    /// Called by `/metrics` in multi-db mode — reads only the shared DB.
    pub async fn load_global_metrics(&self) -> Result<GlobalSummaryMetrics, MemoriaError> {
        // Coverage: how many users are clean / dirty / missing state
        let coverage_sql = format!(
            r#"SELECT
                   COUNT(*) AS total_users,
                   COUNT(CASE WHEN s.user_id IS NULL THEN 1 END) AS missing_users,
                   COUNT(CASE WHEN s.user_id IS NOT NULL AND s.has_pending = 1 THEN 1 END) AS dirty_users,
                   COUNT(CASE WHEN s.user_id IS NOT NULL AND s.has_pending = 0 THEN 1 END) AS ready_users,
                   COUNT(CASE WHEN s.physical_rows > ? THEN 1 END) AS oversized_users
                FROM mem_user_registry r
                LEFT JOIN ({DEDUPED_STATE_SUBQUERY}) s ON s.user_id = r.user_id
                WHERE r.status = 'active'"#
        );
        let coverage = sqlx::query(&coverage_sql)
            .bind(MAX_STATE_ROWS_PER_USER as i64)
            .fetch_one(&self.shared_pool)
            .await
            .map_err(db_err)?;

        // Scalar families from rollups
        let scalar_rows = sqlx::query(
            r#"SELECT r.family, CAST(COALESCE(SUM(r.value), 0) AS SIGNED) AS total
               FROM mem_metrics_user_rollups r
               INNER JOIN mem_user_registry u ON u.user_id = r.user_id
               WHERE u.status = 'active' AND r.bucket = '__total__'
               GROUP BY r.family"#,
        )
        .fetch_all(&self.shared_pool)
        .await
        .map_err(db_err)?;

        // All labelled families in a single query driven by the registry
        let labelled_names: Vec<&str> = FAMILY_REGISTRY
            .iter()
            .filter(|f| f.is_labelled)
            .map(|f| f.family)
            .collect();
        let labelled_rows = if labelled_names.is_empty() {
            Vec::new()
        } else {
            let placeholders: String = labelled_names
                .iter()
                .map(|_| "?")
                .collect::<Vec<_>>()
                .join(",");
            let sql = format!(
                r#"SELECT r.family, r.bucket, CAST(COALESCE(SUM(r.value), 0) AS SIGNED) AS total
                   FROM mem_metrics_user_rollups r
                   INNER JOIN mem_user_registry u ON u.user_id = r.user_id
                   WHERE u.status = 'active' AND r.family IN ({placeholders})
                   GROUP BY r.family, r.bucket"#
            );
            let mut q = sqlx::query(&sql);
            for name in &labelled_names {
                q = q.bind(*name);
            }
            q.fetch_all(&self.shared_pool).await.map_err(db_err)?
        };

        // Oldest refresh age
        let oldest_refresh_sql = format!(
            r#"SELECT
                   MAX(TIMESTAMPDIFF(SECOND, s.refreshed_at, UTC_TIMESTAMP())) AS oldest_age
                FROM ({DEDUPED_STATE_SUBQUERY}) s
                INNER JOIN mem_user_registry r ON r.user_id = s.user_id
                WHERE r.status = 'active'
                  AND s.has_pending = 0
                  AND s.refreshed_at IS NOT NULL"#
        );
        let oldest_refresh = sqlx::query(&oldest_refresh_sql)
            .fetch_one(&self.shared_pool)
            .await
            .map_err(db_err)?;

        // ── Error health ──────────────────────────────────────────
        // Scoped to active users so deactivated/historical state rows
        // don't inflate the outstanding-error counts.
        let error_rows_sql = format!(
            r#"SELECT s.last_error_kind, COUNT(*) AS cnt
               FROM ({LATEST_ERROR_STATE_SUBQUERY}) s
               INNER JOIN mem_user_registry r ON r.user_id = s.user_id AND r.status = 'active'
               GROUP BY s.last_error_kind"#
        );
        let error_rows = sqlx::query(&error_rows_sql)
            .fetch_all(&self.shared_pool)
            .await
            .map_err(db_err)?;

        let newest_error_sql = format!(
            r#"SELECT MIN(TIMESTAMPDIFF(SECOND, s.last_error_at, UTC_TIMESTAMP())) AS newest_age
               FROM ({LATEST_ERROR_STATE_SUBQUERY}) s
               INNER JOIN mem_user_registry r ON r.user_id = s.user_id AND r.status = 'active'"#
        );
        let newest_error = sqlx::query(&newest_error_sql)
            .fetch_one(&self.shared_pool)
            .await
            .map_err(db_err)?;

        // Assemble
        let mut metrics = GlobalSummaryMetrics {
            available: true,
            total_users: optional_i64(&coverage, "total_users"),
            ready_users_total: optional_i64(&coverage, "ready_users"),
            dirty_users_total: optional_i64(&coverage, "dirty_users"),
            missing_users_total: optional_i64(&coverage, "missing_users"),
            oversized_users_total: optional_i64(&coverage, "oversized_users"),
            oldest_ready_refresh_age_secs: clamp_metric_age(
                oldest_refresh
                    .try_get::<Option<i64>, _>("oldest_age")
                    .map_err(db_err)?,
            ),
            newest_error_age_secs: clamp_metric_age(
                newest_error
                    .try_get::<Option<i64>, _>("newest_age")
                    .map_err(db_err)?,
            ),
            ..GlobalSummaryMetrics::default()
        };

        for row in scalar_rows {
            let family: String = row.try_get("family").map_err(db_err)?;
            let total = optional_i64(&row, "total");
            metrics.scalar_totals.insert(family, total);
        }

        for row in labelled_rows {
            let family: String = row.try_get("family").map_err(db_err)?;
            let bucket: String = row.try_get("bucket").map_err(db_err)?;
            let total = optional_i64(&row, "total");
            metrics
                .labelled_totals
                .entry(family)
                .or_default()
                .insert(bucket, total);
        }

        let mut total_users_with_errors: i64 = 0;
        for row in error_rows {
            let kind: String = row.try_get("last_error_kind").map_err(db_err)?;
            let cnt = optional_i64(&row, "cnt");
            total_users_with_errors += cnt;
            metrics.error_counts_by_kind.insert(kind, cnt);
        }
        metrics.users_with_errors = total_users_with_errors;

        Ok(metrics)
    }

    // ── Background worker ─────────────────────────────────────────────────

    pub fn spawn(self: Arc<Self>, shutdown: watch::Receiver<()>) -> tokio::task::JoinHandle<()> {
        tokio::spawn(async move { self.run(shutdown).await })
    }

    async fn run(self: Arc<Self>, mut shutdown: watch::Receiver<()>) {
        let bootstrap_interval = BOOTSTRAP_INTERVAL.max(self.refresh_interval * 4);
        let mut bootstrap_due = Instant::now();
        let mut delay = Duration::ZERO;
        let mut batch_failures = 0;
        loop {
            tokio::select! {
                biased;
                _ = shutdown.changed() => break,
                _ = tokio::time::sleep(delay) => {}
            }
            // The timer sets a minimum gap between passes even when foreground
            // writes continuously make users dirty.
            let pool = &self.shared_pool;
            self.stats.pool_backoff_active.store(0, Ordering::Relaxed);
            let (batch_size, _) = self.refresh_limits();
            if pool.is_closed()
                || PoolHealthLevel::for_pool(pool) == PoolHealthLevel::Saturated
                || batch_size == 0
            {
                self.stats.pool_backoff_active.store(1, Ordering::Relaxed);
                delay = self.refresh_interval;
                continue;
            }
            if Instant::now() >= bootstrap_due {
                self.stats
                    .bootstrap_passes_total
                    .fetch_add(1, Ordering::Relaxed);
                let result = self.bootstrap_missing_users().await;
                bootstrap_due = Instant::now() + bootstrap_interval;
                if let Err(error) = result {
                    self.note_refresh_failure();
                    warn!(%error, "metrics bootstrap failed");
                }
            }

            self.stats
                .claim_passes_total
                .fetch_add(1, Ordering::Relaxed);
            let started = Instant::now();
            let result = self.refresh_batch().await;
            self.stats.inflight_users.store(0, Ordering::Relaxed);
            self.stats
                .last_duration_ms
                .store(started.elapsed().as_millis() as u64, Ordering::Relaxed);
            if let Err(error) = result {
                self.stats.pool_backoff_active.store(1, Ordering::Relaxed);
                self.note_refresh_failure();
                warn!(%error, "metrics rollup refresh failed");
                batch_failures = (batch_failures + 1).min(5);
                delay = (self.refresh_interval * (1 << batch_failures))
                    .min(Duration::from_secs(60))
                    .max(self.refresh_interval)
                    + Duration::from_millis(u64::from(uuid::Uuid::new_v4().as_bytes()[0]));
            } else {
                batch_failures = 0;
                delay = self.refresh_interval;
            }
        }
    }

    fn note_refresh_failure(&self) {
        self.stats.failures_total.fetch_add(1, Ordering::Relaxed);
        self.stats
            .last_failure_epoch_secs
            .store(now_epoch_secs(), Ordering::Relaxed);
    }

    // ── Pool-aware backoff ───────────────────────────────────────────────

    // Claiming needs spare user-pool capacity. An already-claimed batch can
    // still drain one result at a time and react to a typed acquisition error.
    fn refresh_limits(&self) -> (usize, usize) {
        let (batch, concurrency) = match self
            .service
            .db_router
            .as_ref()
            .map(|r| r.global_user_pool())
        {
            Some(pool) if pool.is_closed() => (0, 1),
            Some(pool) => match PoolHealthLevel::for_pool(pool) {
                PoolHealthLevel::Healthy => (self.batch_size, self.max_concurrency),
                PoolHealthLevel::HighUtilization => (
                    (self.batch_size / 2).max(1),
                    (self.max_concurrency / 2).max(1),
                ),
                PoolHealthLevel::Saturated => (0, 1),
                PoolHealthLevel::Empty => ((self.batch_size / 4).max(1), 1),
            },
            None => (self.batch_size, self.max_concurrency),
        };
        self.stats
            .effective_batch_size
            .store(batch as u64, Ordering::Relaxed);
        self.stats
            .effective_concurrency
            .store(concurrency as u64, Ordering::Relaxed);
        if batch < self.batch_size || concurrency < self.max_concurrency {
            self.stats.pool_backoff_active.store(1, Ordering::Relaxed);
        }
        (batch, concurrency)
    }

    async fn upsert_user_state_locked(
        &self,
        user_id: &str,
        mask: DirtyMask,
        eligible_at: NaiveDateTime,
        now: NaiveDateTime,
    ) -> Result<StateUpsertOutcome, MemoriaError> {
        let mut tx = self.shared_pool.begin().await.map_err(db_err)?;

        let has_registry_row = sqlx::query(
            "SELECT user_id FROM mem_user_registry WHERE user_id = ? LIMIT 1 FOR UPDATE",
        )
        .bind(user_id)
        .fetch_optional(&mut *tx)
        .await
        .map_err(db_err)?
        .is_some();

        if !has_registry_row {
            let _ = sqlx::query(
                "SELECT user_id FROM mem_metrics_user_state WHERE user_id = ? LIMIT 1 FOR UPDATE",
            )
            .bind(user_id)
            .fetch_optional(&mut *tx)
            .await
            .map_err(db_err)?;
        }

        let aggregate = sqlx::query(MARK_USER_DIRTY_AGGREGATE_SQL)
            .bind(user_id)
            .fetch_one(&mut *tx)
            .await
            .map_err(db_err)?;

        let row_count = aggregate
            .try_get::<i64, _>("row_count")
            .or_else(|_| aggregate.try_get::<u64, _>("row_count").map(|v| v as i64))
            .map_err(db_err)? as u64;

        if row_count > MAX_STATE_ROWS_PER_USER as u64 {
            tx.rollback().await.map_err(db_err)?;
            return Ok(StateUpsertOutcome {
                inserted: false,
                duplicate_rows_seen: row_count - 1,
            });
        }

        let outcome = if row_count == 0 {
            sqlx::query(MARK_USER_DIRTY_INSERT_SQL)
                .bind(user_id)
                .bind(mask.0)
                .bind(eligible_at)
                .bind(now)
                .execute(&mut *tx)
                .await
                .map_err(db_err)?;
            StateUpsertOutcome {
                inserted: true,
                duplicate_rows_seen: 0,
            }
        } else {
            let merged_pending_mask = aggregate
                .try_get::<u64, _>("merged_pending_mask")
                .or_else(|_| {
                    aggregate
                        .try_get::<i64, _>("merged_pending_mask")
                        .map(|v| v as u64)
                })
                .map_err(db_err)?;
            let max_change_version = aggregate
                .try_get::<u64, _>("max_change_version")
                .or_else(|_| {
                    aggregate
                        .try_get::<i64, _>("max_change_version")
                        .map(|v| v as u64)
                })
                .map_err(db_err)?;

            sqlx::query(MARK_USER_DIRTY_UPDATE_SQL)
                .bind(merged_pending_mask | mask.0)
                .bind(max_change_version.saturating_add(1))
                .bind(eligible_at)
                .bind(now)
                .bind(user_id)
                .execute(&mut *tx)
                .await
                .map_err(db_err)?;

            StateUpsertOutcome {
                inserted: false,
                duplicate_rows_seen: row_count.saturating_sub(1),
            }
        };

        tx.commit().await.map_err(db_err)?;
        Ok(outcome)
    }

    // ── Phase 2: Compute ──────────────────────────────────────────────────

    /// Compute rollup entries for a single user.  Only families triggered by
    /// the claimed mask are computed.  Runs on the global user pool.
    async fn compute_user_rollups(
        &self,
        user: &ClaimedUser,
    ) -> Result<Option<Vec<RollupEntry>>, ComputeError> {
        let mut families_needed = refresh_families(user.claimed_mask).peekable();
        if families_needed.peek().is_none() {
            return Ok(Some(Vec::new()));
        }

        let Some(router) = &self.service.db_router else {
            return Err(ComputeError::User(MemoriaError::Internal(
                "metrics rollup requires multi-db routing".into(),
            )));
        };
        let store = router
            .active_user_store(&user.user_id)
            .await
            .map_err(|error| match error {
                ActiveUserStoreError::Registry(error) => ComputeError::Shared(error),
                ActiveUserStoreError::Store(error) => ComputeError::User(error),
            })?;
        let Some(store) = store else {
            return Ok(None);
        };
        let mut entries = Vec::new();

        for fam in families_needed {
            match compute_family_for_user(fam.family, &user.user_id, &store).await {
                Ok(mut fam_entries) => entries.append(&mut fam_entries),
                Err(
                    error @ (sqlx::Error::PoolTimedOut
                    | sqlx::Error::PoolClosed
                    | sqlx::Error::Io(_)
                    | sqlx::Error::Tls(_)
                    | sqlx::Error::Protocol(_)
                    | sqlx::Error::WorkerCrashed),
                ) => return Err(ComputeError::Shared(error)),
                Err(e) => {
                    warn!(
                        user_id = user.user_id,
                        family = fam.family,
                        error = %e,
                        "failed to compute family for user"
                    );
                    return Err(ComputeError::User(db_err(e)));
                }
            }
        }

        Ok(Some(entries))
    }

    async fn compute_with_lease(&self, user: &ClaimedUser) -> Result<ComputeOutcome, ComputeError> {
        compute_with_renewals(
            self.compute_timeout,
            queue::renewal_delay(user.expires_at, Utc::now().naive_utc()),
            self.compute_user_rollups(user),
            || self.renew_claim(user),
        )
        .await
    }

    async fn refresh_batch(&self) -> Result<(), MemoriaError> {
        let claimed = self.claim_batch().await.map_err(db_err)?;
        self.refresh_claimed(claimed).await
    }

    async fn refresh_claimed(&self, claimed: Vec<ClaimedUser>) -> Result<(), MemoriaError> {
        let mut queued = claimed.into_iter();
        self.stats
            .inflight_users
            .store(queued.len() as u64, Ordering::Relaxed);
        let mut join_set = tokio::task::JoinSet::new();
        let mut published = false;
        let result = loop {
            let (_, concurrency) = self.refresh_limits();
            while join_set.len() < concurrency {
                let Some(user) = queued.next() else { break };
                let manager = self.clone();
                join_set.spawn(async move {
                    let result = manager.compute_with_lease(&user).await;
                    (user, result)
                });
            }

            let Some(result) = join_set.join_next().await else {
                break Ok(());
            };
            self.stats.inflight_users.fetch_sub(1, Ordering::Relaxed);
            let (user, computed) = match result {
                Ok(result) => result,
                Err(error) => {
                    self.note_refresh_failure();
                    warn!(%error, "metrics rollup compute task failed");
                    continue;
                }
            };
            let error_kind = match computed {
                Ok(ComputeOutcome::Ready(entries)) => {
                    self.stats
                        .publication_attempts_total
                        .fetch_add(1, Ordering::Relaxed);
                    match self.publish_rollups(&user, &entries).await {
                        Ok(Publication::Committed) => {
                            published = true;
                            continue;
                        }
                        Ok(Publication::Inactive) => continue,
                        Ok(Publication::Lost) => {
                            self.stats.lost_claims_total.fetch_add(1, Ordering::Relaxed);
                            continue;
                        }
                        Ok(Publication::Expired) => {
                            self.note_refresh_failure();
                            "claim_expired"
                        }
                        Err(error) if is_user_statement_error(&error) => {
                            self.note_refresh_failure();
                            warn!(%error, "metrics rollup publication failed for user");
                            "publish_failed"
                        }
                        Err(error) => break Err(db_err(error)),
                    }
                }
                Ok(ComputeOutcome::Inactive) => continue,
                Ok(ComputeOutcome::Lost) => {
                    self.stats.lost_claims_total.fetch_add(1, Ordering::Relaxed);
                    continue;
                }
                Ok(ComputeOutcome::TimedOut) => {
                    self.note_refresh_failure();
                    "compute_timeout"
                }
                Err(ComputeError::Shared(error)) if !is_user_statement_error(&error) => {
                    break Err(db_err(error));
                }
                Err(error) => {
                    self.note_refresh_failure();
                    let error = match error {
                        ComputeError::Shared(error) => db_err(error),
                        ComputeError::User(error) => error,
                    };
                    warn!(%error, "metrics rollup compute failed");
                    "compute_failed"
                }
            };
            match self.record_user_error(&user, error_kind).await {
                Ok(FailureRecord::Recorded | FailureRecord::Inactive) => {}
                Ok(FailureRecord::Lost) => {
                    self.stats.lost_claims_total.fetch_add(1, Ordering::Relaxed);
                }
                Err(error) if is_user_statement_error(&error) => {
                    warn!(%error, "metrics rollup could not record a user failure");
                }
                Err(error) => break Err(db_err(error)),
            }
        };
        // A shared failure ends this pass. Already-issued work is cancelled
        // and untouched claims can be reclaimed after the lease expires.
        join_set.shutdown().await;
        if published {
            self.stats
                .last_success_epoch_secs
                .store(now_epoch_secs(), Ordering::Relaxed);
            *self.metrics_cache.write().await = None;
        }
        result
    }
}

/// A constraint, invalid row value, or a row-level lock conflict may affect
/// one user's publication. Transport, pool, and shared DB failures end the pass.
fn is_user_statement_error(error: &sqlx::Error) -> bool {
    let Some(error) = error.as_database_error() else {
        return false;
    };
    error.is_unique_violation()
        || error
            .code()
            .is_some_and(|code| code.starts_with("22") || code.starts_with("23") || code == "40001")
        || error
            .try_downcast_ref::<sqlx::mysql::MySqlDatabaseError>()
            .is_some_and(|error| matches!(error.number(), 1205 | 1213))
}

async fn compute_with_renewals<F>(
    budget: Duration,
    initial_delay: Duration,
    compute: impl Future<Output = Result<Option<Vec<RollupEntry>>, ComputeError>>,
    mut renew: impl FnMut() -> F,
) -> Result<ComputeOutcome, ComputeError>
where
    F: Future<Output = Result<Renewal, sqlx::Error>>,
{
    let work = async {
        tokio::pin!(compute);
        let mut renewal_at = tokio::time::Instant::now() + initial_delay;

        loop {
            if renewal_at <= tokio::time::Instant::now() {
                // Check a queued user's lease before polling its first query,
                // including computations that can complete immediately.
                match renew().await.map_err(ComputeError::Shared)? {
                    Renewal::Held(expiry) => {
                        renewal_at = tokio::time::Instant::now()
                            + queue::renewal_delay(expiry, Utc::now().naive_utc());
                    }
                    Renewal::Inactive => return Ok(ComputeOutcome::Inactive),
                    Renewal::Lost => return Ok(ComputeOutcome::Lost),
                }
                continue;
            }
            tokio::select! {
                biased;
                _ = tokio::time::sleep_until(renewal_at) => {}
                result = &mut compute => return Ok(match result? {
                    Some(entries) => ComputeOutcome::Ready(entries),
                    None => ComputeOutcome::Inactive,
                }),
            }
        }
    };
    tokio::time::timeout(budget, work)
        .await
        .unwrap_or(Ok(ComputeOutcome::TimedOut))
}

// ── Family computation ────────────────────────────────────────────────────────

/// Compute rollup entries for a single family from a user's DB.
async fn compute_family_for_user(
    family: &'static str,
    user_id: &str,
    store: &SqlMemoryStore,
) -> Result<Vec<RollupEntry>, sqlx::Error> {
    match family {
        "memory_total" => {
            let total = sqlx::query_scalar::<_, i64>(&format!(
                "SELECT COUNT(*) FROM {} WHERE is_active > 0",
                store.t("mem_memories")
            ))
            .fetch_one(store.pool())
            .await?;
            Ok(vec![RollupEntry {
                family,
                bucket: TOTAL_BUCKET.to_string(),
                value: total,
            }])
        }
        "memory_type" => {
            let rows = sqlx::query(&format!(
                "SELECT memory_type, COUNT(*) AS cnt FROM {} WHERE is_active > 0 GROUP BY memory_type",
                store.t("mem_memories")
            ))
            .fetch_all(store.pool())
            .await?;
            rows.iter()
                .map(|row| {
                    Ok(RollupEntry {
                        family,
                        bucket: row.try_get::<String, _>("memory_type")?,
                        value: optional_i64(row, "cnt"),
                    })
                })
                .collect()
        }
        "feedback_signal" => {
            let rows = sqlx::query(&format!(
                "SELECT signal, COUNT(*) AS cnt FROM {} GROUP BY signal",
                store.t("mem_retrieval_feedback")
            ))
            .fetch_all(store.pool())
            .await?;
            rows.iter()
                .map(|row| {
                    Ok(RollupEntry {
                        family,
                        bucket: row.try_get::<String, _>("signal")?,
                        value: optional_i64(row, "cnt"),
                    })
                })
                .collect()
        }
        "graph_nodes_total" => {
            let total = sqlx::query_scalar::<_, i64>(&format!(
                "SELECT COUNT(*) FROM {} WHERE is_active = 1",
                store.t("memory_graph_nodes")
            ))
            .fetch_one(store.pool())
            .await?;
            Ok(vec![RollupEntry {
                family,
                bucket: TOTAL_BUCKET.to_string(),
                value: total,
            }])
        }
        "graph_edges_total" => {
            let total = sqlx::query_scalar::<_, i64>(&format!(
                "SELECT COUNT(*) FROM {}",
                store.t("memory_graph_edges")
            ))
            .fetch_one(store.pool())
            .await?;
            Ok(vec![RollupEntry {
                family,
                bucket: TOTAL_BUCKET.to_string(),
                value: total,
            }])
        }
        "snapshots_total" => {
            let total = sqlx::query_scalar::<_, i64>(&format!(
                "SELECT COUNT(*) FROM {} WHERE user_id = ? AND status = 'active'",
                store.t("mem_snapshots")
            ))
            .bind(user_id)
            .fetch_one(store.pool())
            .await?;
            Ok(vec![RollupEntry {
                family,
                bucket: TOTAL_BUCKET.to_string(),
                value: total,
            }])
        }
        "branches_extra_total" => {
            let total = sqlx::query_scalar::<_, i64>(&format!(
                "SELECT COUNT(*) FROM {} WHERE user_id = ? AND status = 'active'",
                store.t("mem_branches")
            ))
            .bind(user_id)
            .fetch_one(store.pool())
            .await?;
            Ok(vec![RollupEntry {
                family,
                bucket: TOTAL_BUCKET.to_string(),
                value: total,
            }])
        }
        _ => Ok(Vec::new()),
    }
}

// ── Helpers ───────────────────────────────────────────────────────────────────

fn db_err(e: impl std::fmt::Display) -> MemoriaError {
    MemoriaError::Database(e.to_string())
}

fn optional_i64(row: &sqlx::mysql::MySqlRow, column: &str) -> i64 {
    match row.try_get::<Option<i64>, _>(column) {
        Ok(Some(value)) => value,
        Ok(None) => 0,
        Err(error) => {
            warn!(column, error = %error, "failed to decode metrics aggregate");
            0
        }
    }
}

fn clamp_metric_age(age_secs: Option<i64>) -> Option<i64> {
    age_secs.map(|age| age.max(0))
}

fn now_epoch_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

fn age_from_epoch(epoch_secs: u64) -> Option<u64> {
    if epoch_secs == 0 {
        return None;
    }
    Some(now_epoch_secs().saturating_sub(epoch_secs))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Returns the family names that would be triggered by the given dirty mask.
    fn families_for_mask(mask: u64) -> Vec<&'static str> {
        refresh_families(mask).map(|family| family.family).collect()
    }

    #[tokio::test(start_paused = true)]
    async fn renewed_computation_can_finish_after_the_initial_lease() {
        let started = tokio::time::Instant::now();
        let renewals = AtomicU64::new(0);
        let result = compute_with_renewals(
            Duration::from_secs(COMPUTE_TIMEOUT_DEFAULT_SECS),
            queue::renewal_delay(
                Utc::now().naive_utc() + queue::CLAIM_LEASE,
                Utc::now().naive_utc(),
            ),
            async {
                tokio::time::sleep(Duration::from_secs(65)).await;
                tokio::time::sleep(Duration::from_secs(65)).await;
                Ok(Some(Vec::new()))
            },
            || async {
                renewals.fetch_add(1, Ordering::Relaxed);
                Ok(Renewal::Held(Utc::now().naive_utc() + queue::CLAIM_LEASE))
            },
        )
        .await
        .unwrap();
        assert!(matches!(result, ComputeOutcome::Ready(_)));
        assert_eq!(renewals.load(Ordering::Relaxed), 1);
        assert_eq!(started.elapsed(), Duration::from_secs(130));
    }

    #[tokio::test(start_paused = true)]
    async fn renewals_do_not_extend_the_compute_deadline() {
        let started = tokio::time::Instant::now();
        let renewals = AtomicU64::new(0);
        let result = compute_with_renewals(
            Duration::from_secs(200),
            Duration::from_secs(90),
            std::future::pending(),
            || async {
                renewals.fetch_add(1, Ordering::Relaxed);
                Ok(Renewal::Held(Utc::now().naive_utc() + queue::CLAIM_LEASE))
            },
        )
        .await
        .unwrap();
        assert!(matches!(result, ComputeOutcome::TimedOut));
        assert_eq!(renewals.load(Ordering::Relaxed), 2);
        assert_eq!(started.elapsed(), Duration::from_secs(200));
    }

    #[test]
    fn refresh_scope_includes_only_claimed_families() {
        let mut memory = families_for_mask(DirtyMask::MEMORY.0);
        memory.sort_unstable();
        assert_eq!(memory, vec!["memory_total", "memory_type"]);
        assert_eq!(
            families_for_mask(DirtyMask::FEEDBACK.0),
            vec!["feedback_signal"]
        );
        assert!(families_for_mask(0).is_empty());
    }

    #[test]
    fn dirty_mask_or_merges() {
        let m = DirtyMask::MEMORY | DirtyMask::GRAPH;
        assert!(m.contains(DirtyMask::MEMORY));
        assert!(m.contains(DirtyMask::GRAPH));
        assert!(!m.contains(DirtyMask::FEEDBACK));
    }

    #[test]
    fn dirty_mask_full_contains_all() {
        assert!(DirtyMask::FULL.contains(DirtyMask::MEMORY));
        assert!(DirtyMask::FULL.contains(DirtyMask::FEEDBACK));
        assert!(DirtyMask::FULL.contains(DirtyMask::GRAPH));
        assert!(DirtyMask::FULL.contains(DirtyMask::SNAPSHOT));
        assert!(DirtyMask::FULL.contains(DirtyMask::BRANCH));
    }

    #[test]
    fn dirty_mask_empty() {
        assert!(DirtyMask(0).is_empty());
        assert!(!DirtyMask::MEMORY.is_empty());
    }

    #[test]
    fn family_registry_covers_all_bits() {
        // Every non-FULL dirty bit should trigger at least one family.
        for mask in [
            DirtyMask::MEMORY,
            DirtyMask::FEEDBACK,
            DirtyMask::GRAPH,
            DirtyMask::SNAPSHOT,
            DirtyMask::BRANCH,
        ] {
            let triggered: Vec<_> = FAMILY_REGISTRY
                .iter()
                .filter(|f| mask.contains(f.trigger))
                .collect();
            assert!(
                !triggered.is_empty(),
                "no family triggered by mask {:?}",
                mask
            );
        }
    }

    #[test]
    fn family_registry_has_expected_families() {
        let names: Vec<&str> = FAMILY_REGISTRY.iter().map(|f| f.family).collect();
        assert!(names.contains(&"memory_total"));
        assert!(names.contains(&"memory_type"));
        assert!(names.contains(&"feedback_signal"));
        assert!(names.contains(&"graph_nodes_total"));
        assert!(names.contains(&"graph_edges_total"));
        assert!(names.contains(&"snapshots_total"));
        assert!(names.contains(&"branches_extra_total"));
    }

    #[test]
    fn labelled_families_are_correct() {
        for fam in FAMILY_REGISTRY {
            match fam.family {
                "memory_type" | "feedback_signal" => assert!(fam.is_labelled),
                _ => assert!(!fam.is_labelled),
            }
        }
    }

    #[test]
    fn age_from_epoch_zero_is_none() {
        assert_eq!(age_from_epoch(0), None);
    }

    #[test]
    fn age_from_epoch_recent_is_some() {
        let recent = now_epoch_secs().saturating_sub(5);
        let age = age_from_epoch(recent);
        assert!(age.is_some());
        assert!(age.unwrap() <= 10); // allow some slack
    }

    #[test]
    fn family_registry_rendering_metadata_complete() {
        for fam in FAMILY_REGISTRY {
            assert!(!fam.prom_name.is_empty(), "{}: prom_name empty", fam.family);
            assert!(!fam.prom_help.is_empty(), "{}: prom_help empty", fam.family);
            assert!(
                fam.prom_type == "gauge" || fam.prom_type == "counter",
                "{}: invalid prom_type",
                fam.family
            );
            if fam.is_labelled {
                assert!(
                    fam.label_name.is_some(),
                    "{}: labelled family needs label_name",
                    fam.family
                );
                assert!(
                    fam.legal_buckets.is_some(),
                    "{}: labelled family needs legal_buckets",
                    fam.family
                );
            }
        }
    }

    #[test]
    fn family_registry_legal_buckets_non_empty() {
        for fam in FAMILY_REGISTRY {
            if let Some(buckets) = fam.legal_buckets {
                assert!(
                    !buckets.is_empty(),
                    "{}: legal_buckets defined but empty",
                    fam.family
                );
            }
        }
    }

    // ── Bucket-drift regression guards ────────────────────────────────

    #[test]
    fn memory_type_buckets_match_memoria_core() {
        let fam = FAMILY_REGISTRY
            .iter()
            .find(|f| f.family == "memory_type")
            .expect("memory_type family missing");
        let mut actual: Vec<&str> = fam.legal_buckets.unwrap().to_vec();
        actual.sort();
        let mut expected: Vec<&str> = MemoryType::ALL_NAMES.to_vec();
        expected.sort();
        assert_eq!(
            actual, expected,
            "memory_type legal_buckets drifted from MemoryType::ALL_NAMES"
        );
    }

    #[test]
    fn feedback_signal_buckets_match_canonical_set() {
        let fam = FAMILY_REGISTRY
            .iter()
            .find(|f| f.family == "feedback_signal")
            .expect("feedback_signal family missing");
        let mut actual: Vec<&str> = fam.legal_buckets.unwrap().to_vec();
        actual.sort();
        let mut expected: Vec<&str> = FEEDBACK_SIGNALS.to_vec();
        expected.sort();
        assert_eq!(
            actual, expected,
            "feedback_signal legal_buckets drifted from FEEDBACK_SIGNALS"
        );
    }

    #[test]
    fn render_all_real_memory_types_and_feedback_signals() {
        let mut metrics = GlobalSummaryMetrics::default();
        for (ty, val) in [
            ("semantic", 10),
            ("working", 20),
            ("episodic", 5),
            ("profile", 15),
            ("tool_result", 3),
            ("procedural", 7),
        ] {
            metrics
                .labelled_totals
                .entry("memory_type".into())
                .or_default()
                .insert(ty.into(), val);
        }
        for (sig, val) in [
            ("useful", 8),
            ("irrelevant", 2),
            ("outdated", 1),
            ("wrong", 4),
        ] {
            metrics
                .labelled_totals
                .entry("feedback_signal".into())
                .or_default()
                .insert(sig.into(), val);
        }

        let mut out = String::new();
        render_business_metrics(&mut out, &metrics);

        for ty in MemoryType::ALL_NAMES {
            assert!(
                out.contains(&format!("type=\"{ty}\"")),
                "missing memory type {ty} in rendered output"
            );
        }
        for sig in FEEDBACK_SIGNALS {
            assert!(
                out.contains(&format!("signal=\"{sig}\"")),
                "missing feedback signal {sig} in rendered output"
            );
        }
    }

    // ── Registry-driven rendering ─────────────────────────────────────

    #[test]
    fn render_business_metrics_produces_expected_output() {
        let mut metrics = GlobalSummaryMetrics {
            total_users: 3,
            ..Default::default()
        };
        metrics.scalar_totals.insert("memory_total".into(), 100);
        metrics.scalar_totals.insert("graph_nodes_total".into(), 50);
        metrics.scalar_totals.insert("graph_edges_total".into(), 25);
        metrics.scalar_totals.insert("snapshots_total".into(), 10);
        metrics
            .scalar_totals
            .insert("branches_extra_total".into(), 2);
        metrics
            .labelled_totals
            .entry("memory_type".into())
            .or_default()
            .insert("profile".into(), 60);
        metrics
            .labelled_totals
            .entry("memory_type".into())
            .or_default()
            .insert("semantic".into(), 40);
        metrics
            .labelled_totals
            .entry("feedback_signal".into())
            .or_default()
            .insert("useful".into(), 7);

        let mut out = String::new();
        render_business_metrics(&mut out, &metrics);

        assert!(out.contains("memoria_users_total 3\n"));
        assert!(out.contains("memoria_memories_total{type=\"profile\"} 60\n"));
        assert!(out.contains("memoria_memories_total{type=\"semantic\"} 40\n"));
        assert!(out.contains("memoria_memories_total{type=\"all\"} 100\n"));
        assert!(out.contains("memoria_feedback_total{signal=\"useful\"} 7\n"));
        assert!(out.contains("memoria_graph_nodes_total 50\n"));
        assert!(out.contains("memoria_graph_edges_total 25\n"));
        assert!(out.contains("memoria_snapshots_total 10\n"));
        // branches = total_users + branches_extra_total = 3 + 2 = 5
        assert!(out.contains("memoria_branches_total 5\n"));
    }

    #[test]
    fn render_business_metrics_filters_illegal_buckets() {
        let mut metrics = GlobalSummaryMetrics::default();
        metrics
            .labelled_totals
            .entry("memory_type".into())
            .or_default()
            .insert("working".into(), 10);
        metrics
            .labelled_totals
            .entry("memory_type".into())
            .or_default()
            .insert("ILLEGAL_BUCKET".into(), 999);

        let mut out = String::new();
        render_business_metrics(&mut out, &metrics);

        assert!(out.contains("memoria_memories_total{type=\"working\"} 10\n"));
        assert!(!out.contains("ILLEGAL_BUCKET"));
    }

    #[test]
    fn render_help_type_emitted_once_per_prom_name() {
        let metrics = GlobalSummaryMetrics::default();
        let mut out = String::new();
        render_business_metrics(&mut out, &metrics);
        // memoria_memories_total is shared by memory_type and memory_total
        let help_count = out.matches("# HELP memoria_memories_total").count();
        assert_eq!(help_count, 1, "HELP should be emitted once");
        let type_count = out.matches("# TYPE memoria_memories_total").count();
        assert_eq!(type_count, 1, "TYPE should be emitted once");
    }

    // ── Error health rendering ────────────────────────────────────────

    #[test]
    fn render_error_health_empty_state() {
        let metrics = GlobalSummaryMetrics::default();
        let mut out = String::new();
        render_error_health_metrics(&mut out, &metrics);
        assert!(out.contains("memoria_metrics_summary_errors_by_kind{kind=\"none\"} 0\n"));
        assert!(out.contains("memoria_metrics_summary_users_with_errors 0\n"));
        assert!(out.contains("memoria_metrics_summary_newest_error_age_seconds 0\n"));
    }

    #[test]
    fn render_error_health_with_errors() {
        let mut metrics = GlobalSummaryMetrics::default();
        metrics
            .error_counts_by_kind
            .insert("compute_failed".into(), 3);
        metrics.users_with_errors = 3;
        metrics.newest_error_age_secs = Some(120);

        let mut out = String::new();
        render_error_health_metrics(&mut out, &metrics);
        assert!(out.contains("memoria_metrics_summary_errors_by_kind{kind=\"compute_failed\"} 3\n"));
        assert!(out.contains("memoria_metrics_summary_users_with_errors 3\n"));
        assert!(out.contains("memoria_metrics_summary_newest_error_age_seconds 120\n"));
    }

    // ── Bootstrap constants ────────────────────────────────────────────

    #[test]
    fn bootstrap_batch_size_is_bounded() {
        // BOOTSTRAP_BATCH_SIZE must be small enough to avoid fan-out on
        // startup but large enough to converge in reasonable time.
        assert!(
            BOOTSTRAP_BATCH_SIZE > 0 && BOOTSTRAP_BATCH_SIZE <= 200,
            "BOOTSTRAP_BATCH_SIZE={BOOTSTRAP_BATCH_SIZE} out of sane range"
        );
    }

    #[test]
    fn bootstrap_seeds_with_full_mask() {
        // The INSERT in bootstrap_missing_users binds DirtyMask::FULL.0.
        // Verify FULL triggers every family so bootstrapped users get a
        // complete initial refresh.
        let fams = families_for_mask(DirtyMask::FULL.0);
        assert_eq!(
            fams.len(),
            FAMILY_REGISTRY.len(),
            "FULL mask must trigger all {} families",
            FAMILY_REGISTRY.len()
        );
    }

    #[test]
    fn mark_user_dirty_sql_avoids_matrixone_upsert_path() {
        assert!(
            !MARK_USER_DIRTY_INSERT_SQL.contains("ON DUPLICATE KEY UPDATE"),
            "mark_user_dirty must avoid MatrixOne's buggy ON DUPLICATE KEY UPDATE path"
        );
        assert!(
            MARK_USER_DIRTY_AGGREGATE_SQL.contains("BIT_OR(pending_mask)"),
            "mark_user_dirty must merge pending bits across duplicate legacy rows"
        );
        assert!(
            MARK_USER_DIRTY_UPDATE_SQL.contains("change_version = ?"),
            "mark_user_dirty must rewrite duplicate rows to one logical version"
        );
        assert!(
            !MARK_USER_DIRTY_UPDATE_SQL.contains("change_version = change_version + 1"),
            "duplicate rows must not diverge in change_version"
        );
    }

    #[test]
    fn dedup_state_queries_group_by_user() {
        assert!(
            DISTINCT_STATE_USERS_SUBQUERY.contains("GROUP BY user_id"),
            "bootstrap missing-user scan must dedupe by user_id"
        );
        assert!(
            DEDUPED_STATE_SUBQUERY.contains("BIT_OR(pending_mask)"),
            "coverage queries must merge duplicate pending bits"
        );
        assert!(
            DEDUPED_STATE_SUBQUERY.contains("GROUP BY user_id"),
            "coverage queries must collapse duplicate state rows"
        );
        assert!(
            LATEST_ERROR_STATE_SUBQUERY.contains("GROUP BY s.user_id"),
            "error health queries must count each user at most once"
        );
    }

    // ── Error-clear-on-success semantics ──────────────────────────────

    #[test]
    fn render_error_health_cleared_after_success() {
        // Simulate: user had an error, then succeeded → error fields cleared.
        // The GlobalSummaryMetrics should reflect zero outstanding errors.
        let metrics = GlobalSummaryMetrics {
            users_with_errors: 0,
            error_counts_by_kind: BTreeMap::new(),
            newest_error_age_secs: None,
            ..GlobalSummaryMetrics::default()
        };

        let mut out = String::new();
        render_error_health_metrics(&mut out, &metrics);
        assert!(
            out.contains("memoria_metrics_summary_users_with_errors 0\n"),
            "after successful refresh, users_with_errors should be 0"
        );
        assert!(
            out.contains("memoria_metrics_summary_errors_by_kind{kind=\"none\"} 0\n"),
            "after successful refresh, errors_by_kind should show none"
        );
        assert!(
            out.contains("memoria_metrics_summary_newest_error_age_seconds 0\n"),
            "after successful refresh, newest error age should be 0"
        );
    }

    #[test]
    fn error_set_then_clear_lifecycle() {
        // Simulate the full lifecycle: start clean → error → success → clean.
        // Step 1: Clean state
        let clean = GlobalSummaryMetrics::default();
        assert_eq!(clean.users_with_errors, 0);

        // Step 2: Error recorded (would be done by record_user_error)
        let mut errored = clean.clone();
        errored.users_with_errors = 1;
        errored
            .error_counts_by_kind
            .insert("compute_failed".into(), 1);
        errored.newest_error_age_secs = Some(10);
        assert_eq!(errored.users_with_errors, 1);

        // Step 3: Successful refresh clears errors (flush_state sets NULL)
        // → next load_global_metrics sees no error rows for that user
        let post_success = GlobalSummaryMetrics {
            users_with_errors: 0,
            error_counts_by_kind: BTreeMap::new(),
            newest_error_age_secs: None,
            ..errored.clone()
        };
        assert_eq!(post_success.users_with_errors, 0);
        assert!(post_success.error_counts_by_kind.is_empty());

        // Verify rendering reflects clean state
        let mut out = String::new();
        render_error_health_metrics(&mut out, &post_success);
        assert!(out.contains("memoria_metrics_summary_users_with_errors 0\n"));
    }

    #[test]
    fn clamp_metric_age_never_returns_negative_values() {
        assert_eq!(clamp_metric_age(Some(-57)), Some(0));
        assert_eq!(clamp_metric_age(Some(12)), Some(12));
        assert_eq!(clamp_metric_age(None), None);
    }
}
