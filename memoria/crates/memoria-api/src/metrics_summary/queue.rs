use super::{
    refresh_families, ClaimedUser, MetricsSummaryManager, RollupEntry, ROLLUP_FLUSH_CHUNK_ROWS,
};
use chrono::{NaiveDateTime, TimeDelta, Utc};
use sqlx::{MySql, QueryBuilder, Row, Transaction};
use std::collections::{BTreeMap, BTreeSet};
use std::time::Duration;

pub(super) const CLAIM_LEASE: Duration = Duration::from_secs(120);
// Small legacy duplicates can still be merged. Larger sets require data repair;
// the worker must not buffer or update them.
pub(super) const MAX_STATE_ROWS_PER_USER: usize = 64;
const CLAIM_RENEWAL_MARGIN: Duration = Duration::from_secs(30);
const FAILURE_RETRY_MIN: i64 = 5;
const FAILURE_RETRY_MAX: i64 = 300;

#[derive(Debug, PartialEq, Eq)]
pub(super) enum Publication {
    Committed,
    Expired,
    Inactive,
    Lost,
}

#[derive(Debug, PartialEq, Eq)]
pub(super) enum Renewal {
    Held(NaiveDateTime),
    Inactive,
    Lost,
}

#[derive(Debug, PartialEq, Eq)]
pub(super) enum FailureRecord {
    Recorded,
    Inactive,
    Lost,
}

pub(super) fn renewal_delay(expiry: NaiveDateTime, now: NaiveDateTime) -> Duration {
    (expiry - now)
        .to_std()
        .unwrap_or_default()
        .saturating_sub(CLAIM_RENEWAL_MARGIN)
}

struct StateRow {
    user_id: String,
    pending_mask: u64,
    has_pending: bool,
    version: u64,
    eligible_at: NaiveDateTime,
    token: Option<String>,
    expires_at: Option<NaiveDateTime>,
    last_error_at: Option<NaiveDateTime>,
}

impl StateRow {
    fn has_live_claim(&self, now: NaiveDateTime) -> bool {
        self.expires_at.is_some_and(|expiry| expiry > now)
    }
}

impl MetricsSummaryManager {
    pub(super) async fn claim_batch(&self) -> Result<Vec<ClaimedUser>, sqlx::Error> {
        let (limit, _) = self.refresh_limits();
        if limit == 0 {
            return Ok(Vec::new());
        }
        let now = Utc::now().naive_utc();
        // Rank logical users, and count all their rows before checking timing.
        // Pending or leased subsets cannot hide an oversized group.
        let candidates = sqlx::query_scalar::<_, String>(
            r#"SELECT s.user_id
               FROM (
                   SELECT user_id, MIN(CASE WHEN has_pending = 1 THEN next_eligible_at END) AS due_at,
                          MAX(claim_expires_at) AS lease_until
                   FROM mem_metrics_user_state
                   GROUP BY user_id
                   HAVING COUNT(*) <= ?
               ) s
               INNER JOIN mem_user_registry r ON s.user_id = r.user_id
               WHERE r.status = 'active' AND s.due_at <= ?
                 AND (s.lease_until IS NULL OR s.lease_until <= ?)
               ORDER BY s.due_at, s.user_id LIMIT ?"#,
        )
        .bind(MAX_STATE_ROWS_PER_USER as i64)
        .bind(now)
        .bind(now)
        .bind(limit as i64)
        .fetch_all(&self.shared_pool)
        .await?;
        self.claim_users(candidates).await
    }

    pub(super) async fn claim_users(
        &self,
        mut candidates: Vec<String>,
    ) -> Result<Vec<ClaimedUser>, sqlx::Error> {
        if candidates.is_empty() {
            return Ok(Vec::new());
        }
        candidates.sort_unstable();
        candidates.dedup();
        let mut tx = self.shared_pool.begin().await?;
        let active = lock_active_users(&mut tx, &candidates).await?;
        let rows = lock_state(&mut tx, &active).await?;
        let now = Utc::now().naive_utc();
        let expires_at = now + CLAIM_LEASE;
        let token = uuid::Uuid::new_v4().to_string();

        // A legacy table can have multiple physical rows per user. Claim the
        // logical user only if none of its rows has a current lease.
        let mut blocked = BTreeSet::new();
        let mut due = BTreeSet::new();
        let mut users = BTreeMap::<String, ClaimedUser>::new();
        for row in rows {
            if row.has_live_claim(now) {
                blocked.insert(row.user_id.clone());
            }
            if row.has_pending && row.eligible_at <= now {
                due.insert(row.user_id.clone());
            }
            let user = users
                .entry(row.user_id.clone())
                .or_insert_with(|| ClaimedUser {
                    user_id: row.user_id,
                    claimed_version: 0,
                    claimed_mask: 0,
                    token: token.clone(),
                    expires_at,
                });
            user.claimed_version = user.claimed_version.max(row.version);
            user.claimed_mask |= row.pending_mask;
        }
        let claimed: Vec<_> = users
            .into_values()
            .filter(|user| due.contains(&user.user_id) && !blocked.contains(&user.user_id))
            .collect();
        if !claimed.is_empty() {
            // The registry and state rows are locked until commit, so the
            // eligibility decision and returned work match this update.
            let mut query = QueryBuilder::new("UPDATE mem_metrics_user_state SET claim_token = ");
            query
                .push_bind(&token)
                .push(", claim_expires_at = ")
                .push_bind(expires_at)
                .push(", updated_at = ")
                .push_bind(now)
                .push(" WHERE user_id IN (");
            let mut ids = query.separated(", ");
            for user in &claimed {
                ids.push_bind(&user.user_id);
            }
            ids.push_unseparated(")");
            query.build().execute(&mut *tx).await?;
        }
        tx.commit().await?;
        Ok(claimed)
    }

    pub(super) async fn renew_claim(&self, user: &ClaimedUser) -> Result<Renewal, sqlx::Error> {
        let ids = std::slice::from_ref(&user.user_id);
        let mut tx = self.shared_pool.begin().await?;
        let active = lock_active_users(&mut tx, ids).await?;
        if active.is_empty() {
            tx.rollback().await?;
            return Ok(Renewal::Inactive);
        }
        let rows = lock_state(&mut tx, &active).await?;
        // An expired lease can be renewed only if nobody else has installed
        // a new token. Claim and renewal take the same locks.
        if !owns_token(&rows, user) {
            tx.rollback().await?;
            return Ok(Renewal::Lost);
        }
        let now = Utc::now().naive_utc();
        let expires_at = now + CLAIM_LEASE;
        sqlx::query(
            r#"UPDATE mem_metrics_user_state SET claim_expires_at = ?, updated_at = ?
               WHERE user_id = ? AND claim_token = ?"#,
        )
        .bind(expires_at)
        .bind(now)
        .bind(&user.user_id)
        .bind(&user.token)
        .execute(&mut *tx)
        .await?;
        tx.commit().await?;
        Ok(Renewal::Held(expires_at))
    }

    pub(super) async fn publish_rollups(
        &self,
        user: &ClaimedUser,
        entries: &[RollupEntry],
    ) -> Result<Publication, sqlx::Error> {
        let ids = std::slice::from_ref(&user.user_id);
        let mut tx = self.shared_pool.begin().await?;
        let active = lock_active_users(&mut tx, ids).await?;
        if active.is_empty() {
            tx.rollback().await?;
            return Ok(Publication::Inactive);
        }
        let rows = lock_state(&mut tx, &active).await?;
        let now = Utc::now().naive_utc();
        if !owns_token(&rows, user) {
            tx.rollback().await?;
            return Ok(Publication::Lost);
        }
        if rows.iter().any(|row| !row.has_live_claim(now)) {
            tx.rollback().await?;
            return Ok(Publication::Expired);
        }

        let families: Vec<_> = refresh_families(user.claimed_mask)
            .map(|family| family.family)
            .collect();
        if !families.is_empty() {
            let mut query =
                QueryBuilder::new("DELETE FROM mem_metrics_user_rollups WHERE user_id = ");
            query.push_bind(&user.user_id).push(" AND family IN (");
            let mut names = query.separated(", ");
            for family in families {
                names.push_bind(family);
            }
            names.push_unseparated(")");
            query.build().execute(&mut *tx).await?;
        }

        for chunk in entries.chunks(ROLLUP_FLUSH_CHUNK_ROWS) {
            let mut query = QueryBuilder::new(
                "INSERT INTO mem_metrics_user_rollups (user_id, family, bucket, value, refreshed_version, updated_at) ",
            );
            query.push_values(chunk, |mut values, entry| {
                values
                    .push_bind(&user.user_id)
                    .push_bind(entry.family)
                    .push_bind(&entry.bucket)
                    .push_bind(entry.value)
                    .push_bind(user.claimed_version)
                    .push_bind(now);
            });
            if let Err(error) = query.build().execute(&mut *tx).await {
                tx.rollback().await?;
                return Err(error);
            }
        }

        let version = rows.iter().map(|row| row.version).max().unwrap_or_default();
        let pending = pending_after_refresh(
            rows.iter().fold(0, |mask, row| mask | row.pending_mask),
            version,
            user.claimed_version,
            user.claimed_mask,
        );
        sqlx::query(
            r#"UPDATE mem_metrics_user_state SET
                   pending_mask = ?, has_pending = ?, last_refreshed_version = ?,
                   refreshed_at = ?, last_error_kind = NULL, last_error_at = NULL,
                   claim_token = NULL, claim_expires_at = NULL, updated_at = ?
               WHERE user_id = ? AND claim_token = ?"#,
        )
        .bind(pending)
        .bind(pending != 0)
        .bind(user.claimed_version)
        .bind(now)
        .bind(now)
        .bind(&user.user_id)
        .bind(&user.token)
        .execute(&mut *tx)
        .await?;
        tx.commit().await?;
        Ok(Publication::Committed)
    }

    pub(super) async fn record_user_error(
        &self,
        user: &ClaimedUser,
        error_kind: &str,
    ) -> Result<FailureRecord, sqlx::Error> {
        let ids = std::slice::from_ref(&user.user_id);
        let mut tx = self.shared_pool.begin().await?;
        let active = lock_active_users(&mut tx, ids).await?;
        if active.is_empty() {
            tx.rollback().await?;
            return Ok(FailureRecord::Inactive);
        }
        let rows = lock_state(&mut tx, &active).await?;
        let now = Utc::now().naive_utc();
        // An expired attempt may schedule its retry if the token is still
        // current. It cannot change another worker's lease.
        if !owns_token(&rows, user) {
            tx.rollback().await?;
            return Ok(FailureRecord::Lost);
        }
        // Reuse the persisted retry window. Foreground writes preserve the
        // retry timestamp while an error is outstanding.
        let previous = rows
            .iter()
            .filter_map(|row| row.last_error_at.map(|last| row.eligible_at - last))
            .max()
            .unwrap_or_default();
        let jitter = i64::from(uuid::Uuid::new_v4().as_bytes()[0]);
        let next = now + retry_delay(previous, jitter);
        sqlx::query(
            r#"UPDATE mem_metrics_user_state SET
                   last_error_kind = ?, last_error_at = ?,
                   next_eligible_at = ?,
                   claim_token = NULL, claim_expires_at = NULL, updated_at = ?
               WHERE user_id = ? AND claim_token = ?"#,
        )
        .bind(error_kind)
        .bind(now)
        .bind(next)
        .bind(now)
        .bind(&user.user_id)
        .bind(&user.token)
        .execute(&mut *tx)
        .await?;
        tx.commit().await?;
        Ok(FailureRecord::Recorded)
    }
}

fn retry_delay(previous: TimeDelta, jitter: i64) -> TimeDelta {
    let base = previous
        .num_seconds()
        .saturating_mul(2)
        .clamp(FAILURE_RETRY_MIN, FAILURE_RETRY_MAX);
    TimeDelta::seconds((base + jitter % (base / 4 + 1)).min(FAILURE_RETRY_MAX))
}

fn owns_token(rows: &[StateRow], user: &ClaimedUser) -> bool {
    !rows.is_empty()
        && rows
            .iter()
            .all(|row| row.token.as_deref() == Some(user.token.as_str()))
}

fn pending_after_refresh(
    pending: u64,
    current_version: u64,
    claimed_version: u64,
    claimed_mask: u64,
) -> u64 {
    if current_version == claimed_version {
        pending & !claimed_mask
    } else {
        pending
    }
}

// Same lock order as mark_user_dirty. Acquiring the registry lock first
// also prevents a concurrent deactivation from changing eligibility mid-write.
async fn lock_active_users(
    tx: &mut Transaction<'_, MySql>,
    users: &[String],
) -> Result<Vec<String>, sqlx::Error> {
    let mut query = QueryBuilder::new(
        "SELECT user_id FROM mem_user_registry WHERE status = 'active' AND user_id IN (",
    );
    let mut ids = query.separated(", ");
    for user in users {
        ids.push_bind(user);
    }
    ids.push_unseparated(") ORDER BY user_id FOR UPDATE");
    query.build_query_scalar().fetch_all(&mut **tx).await
}

async fn lock_state(
    tx: &mut Transaction<'_, MySql>,
    users: &[String],
) -> Result<Vec<StateRow>, sqlx::Error> {
    if users.is_empty() {
        return Ok(Vec::new());
    }
    let mut query = QueryBuilder::new(
        "SELECT user_id, pending_mask, has_pending, change_version, next_eligible_at, \
         claim_token, claim_expires_at, last_error_at FROM mem_metrics_user_state WHERE user_id IN (",
    );
    let mut ids = query.separated(", ");
    for user in users {
        ids.push_bind(user);
    }
    let max_rows = users.len() * MAX_STATE_ROWS_PER_USER;
    ids.push_unseparated(") LIMIT ");
    query.push_bind((max_rows + 1) as i64).push(" FOR UPDATE");
    let rows = query.build().fetch_all(&mut **tx).await?;
    if rows.len() > max_rows {
        // The result may be truncated. Do not use any rows to authorize writes.
        tracing::warn!(max_rows, "metrics state lock read exceeded its row limit");
        return Ok(Vec::new());
    }

    let mut rows = rows
        .into_iter()
        .map(|row| {
            let unsigned = |column| {
                row.try_get::<u64, _>(column)
                    .or_else(|_| row.try_get::<i64, _>(column).map(|value| value as u64))
            };
            Ok(StateRow {
                user_id: row.try_get("user_id")?,
                pending_mask: unsigned("pending_mask")?,
                has_pending: row.try_get("has_pending")?,
                version: unsigned("change_version")?,
                eligible_at: row.try_get("next_eligible_at")?,
                token: row.try_get("claim_token")?,
                expires_at: row.try_get("claim_expires_at")?,
                last_error_at: row.try_get("last_error_at")?,
            })
        })
        .collect::<Result<Vec<_>, sqlx::Error>>()?;

    // A single user's rows may exceed its limit even if the batch fits. Keep
    // other users whose full state was fetched and skip writes for that user.
    let mut counts = BTreeMap::new();
    for row in &rows {
        *counts.entry(row.user_id.as_str()).or_insert(0) += 1;
    }
    let oversized: BTreeSet<_> = counts
        .into_iter()
        .filter(|(_, count)| *count > MAX_STATE_ROWS_PER_USER)
        .map(|(id, _)| id.to_owned())
        .collect();
    if !oversized.is_empty() {
        tracing::warn!(
            users = oversized.len(),
            "metrics state has oversized duplicate groups"
        );
        rows.retain(|row| !oversized.contains(&row.user_id));
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::metrics_summary::{ComputeOutcome, DirtyMask};

    #[test]
    fn only_the_claimed_bits_of_the_claimed_version_are_cleared() {
        let pending = (DirtyMask::MEMORY | DirtyMask::FEEDBACK).0;
        assert_eq!(
            pending_after_refresh(pending, 4, 4, DirtyMask::MEMORY.0),
            DirtyMask::FEEDBACK.0
        );
        assert_eq!(
            pending_after_refresh(pending, 5, 4, DirtyMask::MEMORY.0),
            pending
        );
        assert_eq!(pending_after_refresh(pending, 4, 4, DirtyMask::FULL.0), 0);
    }

    #[test]
    fn queued_claims_request_renewal_before_they_expire() {
        let now = Utc::now().naive_utc();
        assert_eq!(
            renewal_delay(now + CLAIM_LEASE, now),
            Duration::from_secs(90)
        );
        assert_eq!(
            renewal_delay(now + TimeDelta::seconds(12), now),
            Duration::ZERO
        );
        assert_eq!(
            renewal_delay(now - TimeDelta::seconds(1), now),
            Duration::ZERO
        );
    }

    #[test]
    fn retry_delay_grows_and_is_bounded() {
        assert_eq!(retry_delay(TimeDelta::zero(), 0), TimeDelta::seconds(5));
        assert!(retry_delay(TimeDelta::seconds(5), 3) >= TimeDelta::seconds(10));
        assert_eq!(
            retry_delay(TimeDelta::seconds(300), 255),
            TimeDelta::seconds(300)
        );
    }

    async fn database_fixture() -> (
        MetricsSummaryManager,
        memoria_test_utils::MultiDbTestContext,
    ) {
        let url = std::env::var("DATABASE_URL")
            .expect("DATABASE_URL required for the MatrixOne regression");
        let context =
            memoria_test_utils::MultiDbTestContext::new(&url, "metrics_queue", 4, None, None).await;
        let mut manager = MetricsSummaryManager::new(
            context.service(),
            context.shared_pool(),
            Default::default(),
        );
        manager.refresh_debounce = std::time::Duration::ZERO;
        manager.ensure_schema().await.unwrap();
        (manager, context)
    }

    async fn seed_pending(manager: &MetricsSummaryManager, user: &str, status: &str) {
        sqlx::query(
            "INSERT INTO mem_user_registry (user_id, db_name, status, created_at, updated_at) \
             VALUES (?, ?, ?, NOW(), NOW())",
        )
        .bind(user)
        .bind(format!("test_{user}"))
        .bind(status)
        .execute(&manager.shared_pool)
        .await
        .unwrap();
        manager
            .mark_user_dirty(user, DirtyMask::MEMORY)
            .await
            .unwrap();
    }

    async fn expire_claim(manager: &MetricsSummaryManager, user: &str) {
        sqlx::query("UPDATE mem_metrics_user_state SET claim_expires_at = ? WHERE user_id = ?")
            .bind(Utc::now().naive_utc() - TimeDelta::seconds(1))
            .bind(user)
            .execute(&manager.shared_pool)
            .await
            .unwrap();
    }

    fn memory_total(value: i64) -> RollupEntry {
        RollupEntry {
            family: "memory_total",
            bucket: "__total__".into(),
            value,
        }
    }

    #[tokio::test]
    #[ignore = "requires MatrixOne"]
    async fn database_oversized_state_is_skipped_without_starving_healthy_users() {
        let (manager, _context) = database_fixture().await;
        for user in ["oversized", "legacy", "healthy"] {
            seed_pending(&manager, user, "active").await;
        }
        let previous_claim = manager
            .claim_users(vec!["oversized".into()])
            .await
            .unwrap()
            .pop()
            .unwrap();
        expire_claim(&manager, "oversized").await;

        // Only this isolated database's fixture drops the uniqueness constraint.
        // The incident was readable on MatrixOne despite catalog uniqueness.
        let pool = &manager.shared_pool;
        sqlx::raw_sql(
            "CREATE TABLE duplicate_state AS SELECT * FROM mem_metrics_user_state;
             DROP TABLE mem_metrics_user_state;
             ALTER TABLE duplicate_state RENAME TO mem_metrics_user_state;",
        )
        .execute(pool)
        .await
        .unwrap();
        sqlx::query(&format!(
            "INSERT INTO mem_metrics_user_state
             SELECT s.* FROM (SELECT * FROM mem_metrics_user_state WHERE user_id = 'oversized') s
             CROSS JOIN generate_series(1, {MAX_STATE_ROWS_PER_USER}) AS copies",
        ))
        .execute(pool)
        .await
        .unwrap();
        sqlx::query(
            "INSERT INTO mem_metrics_user_state
             SELECT * FROM mem_metrics_user_state WHERE user_id = 'legacy'",
        )
        .execute(pool)
        .await
        .unwrap();

        assert!(manager
            .claim_users(vec!["oversized".into()])
            .await
            .unwrap()
            .is_empty());
        assert_eq!(
            manager.renew_claim(&previous_claim).await.unwrap(),
            Renewal::Lost
        );
        assert_eq!(
            manager.publish_rollups(&previous_claim, &[]).await.unwrap(),
            Publication::Lost
        );
        assert_eq!(
            manager
                .record_user_error(&previous_claim, "stale")
                .await
                .unwrap(),
            FailureRecord::Lost
        );
        manager
            .mark_user_dirty("oversized", DirtyMask::FEEDBACK)
            .await
            .unwrap();
        let stats = sqlx::query_as::<_, (i64, i64)>(
            "SELECT COUNT(*), COUNT(CASE WHEN change_version <> 1 THEN 1 END)
             FROM mem_metrics_user_state WHERE user_id = 'oversized'",
        )
        .fetch_one(pool)
        .await
        .unwrap();
        assert_eq!(stats, (MAX_STATE_ROWS_PER_USER as i64 + 1, 0));

        let mixed = manager
            .claim_users(vec!["oversized".into(), "healthy".into()])
            .await
            .unwrap();
        assert_eq!(mixed.len(), 1);
        assert_eq!(mixed[0].user_id, "healthy");
        expire_claim(&manager, "healthy").await;

        let ready = manager.claim_batch().await.unwrap();
        assert_eq!(
            ready
                .iter()
                .map(|user| user.user_id.as_str())
                .collect::<Vec<_>>(),
            ["healthy", "legacy"]
        );
        for user in &ready {
            assert_eq!(
                manager
                    .publish_rollups(user, &[memory_total(2)])
                    .await
                    .unwrap(),
                Publication::Committed
            );
        }
        assert!(manager.claim_batch().await.unwrap().is_empty());
        assert_eq!(
            manager
                .load_global_metrics()
                .await
                .unwrap()
                .oversized_users_total,
            1
        );
    }

    #[tokio::test]
    #[ignore = "requires MatrixOne"]
    async fn database_claims_fence_stale_workers_and_retry_failures() {
        let (manager, _context) = database_fixture().await;
        seed_pending(&manager, "active", "active").await;
        seed_pending(&manager, "inactive", "inactive").await;
        let pool = &manager.shared_pool;
        sqlx::query(
            "INSERT INTO mem_metrics_user_rollups (user_id, family, bucket, value, refreshed_version, updated_at)              VALUES ('active', 'feedback_signal', 'useful', 9, 0, NOW())",
        )
        .execute(pool)
        .await
        .unwrap();

        let (first, second) = tokio::join!(
            manager.claim_users(vec!["active".into(), "inactive".into()]),
            manager.claim_users(vec!["active".into(), "inactive".into()]),
        );
        let mut claimed = first.unwrap();
        claimed.extend(second.unwrap());
        assert_eq!(claimed.len(), 1);
        let old = claimed.pop().unwrap();
        assert_eq!(old.user_id, "active");
        assert!(manager.claim_batch().await.unwrap().is_empty());

        expire_claim(&manager, "active").await;
        assert_eq!(
            manager
                .publish_rollups(&old, &[memory_total(8)])
                .await
                .unwrap(),
            Publication::Expired
        );
        // Give the queued attempt an empty mask so the test exercises
        // renewal before computation without needing a separate user DB.
        let queued = ClaimedUser {
            user_id: old.user_id.clone(),
            claimed_version: old.claimed_version,
            claimed_mask: 0,
            token: old.token.clone(),
            expires_at: Utc::now().naive_utc() - TimeDelta::seconds(1),
        };
        assert!(matches!(
            manager.compute_with_lease(&queued).await.unwrap(),
            ComputeOutcome::Ready(entries) if entries.is_empty()
        ));
        assert!(manager.claim_batch().await.unwrap().is_empty());

        expire_claim(&manager, "active").await;
        let winner = manager.claim_batch().await.unwrap().pop().unwrap();
        assert_ne!(old.token, winner.token);
        assert_eq!(
            manager
                .publish_rollups(&old, &[memory_total(11)])
                .await
                .unwrap(),
            Publication::Lost
        );
        assert_eq!(manager.renew_claim(&old).await.unwrap(), Renewal::Lost);
        assert_eq!(
            manager.record_user_error(&old, "stale").await.unwrap(),
            FailureRecord::Lost
        );

        // A concurrent mutation must survive publication of the older snapshot.
        manager
            .mark_user_dirty("active", DirtyMask::MEMORY)
            .await
            .unwrap();
        assert_eq!(
            manager
                .publish_rollups(&winner, &[memory_total(22)])
                .await
                .unwrap(),
            Publication::Committed
        );
        let current = manager.claim_batch().await.unwrap().pop().unwrap();
        assert!(current.claimed_version > winner.claimed_version);

        // The old row was already deleted inside the transaction when an
        // INSERT with duplicate primary keys fails. It must remain visible.
        let row_error = manager
            .publish_rollups(&current, &[memory_total(33), memory_total(44)])
            .await
            .unwrap_err();
        assert!(
            super::super::is_user_statement_error(&row_error),
            "{row_error}"
        );
        let summary = sqlx::query_scalar::<_, i64>(
            "SELECT value FROM mem_metrics_user_rollups WHERE user_id = 'active' AND family = 'memory_total'",
        )
        .fetch_one(pool)
        .await
        .unwrap();
        assert_eq!(summary, 22);

        expire_claim(&manager, "active").await;
        assert_eq!(
            manager
                .record_user_error(&current, "publish_failed")
                .await
                .unwrap(),
            FailureRecord::Recorded
        );
        let read_retry_at = || {
            sqlx::query_scalar::<_, NaiveDateTime>(
                "SELECT next_eligible_at FROM mem_metrics_user_state WHERE user_id = 'active'",
            )
            .fetch_one(pool)
        };
        let retry_at = read_retry_at().await.unwrap();
        let mut foreground = manager.clone();
        foreground.refresh_debounce = Duration::from_secs(30);
        foreground
            .mark_user_dirty("active", DirtyMask::MEMORY)
            .await
            .unwrap();
        let current_retry_at = read_retry_at().await.unwrap();
        assert_eq!(current_retry_at, retry_at);
        assert!(manager.claim_batch().await.unwrap().is_empty());
        assert!(retry_at > Utc::now().naive_utc());

        // Simulate the retry becoming due and check that a committed refresh
        // clears the previous failure.
        sqlx::query(
            "UPDATE mem_metrics_user_state SET next_eligible_at = ? WHERE user_id = 'active'",
        )
        .bind(Utc::now().naive_utc() - TimeDelta::seconds(1))
        .execute(pool)
        .await
        .unwrap();
        let retried = manager.claim_batch().await.unwrap().pop().unwrap();
        assert_eq!(
            manager
                .publish_rollups(&retried, &[memory_total(55)])
                .await
                .unwrap(),
            Publication::Committed
        );
        assert!(manager.claim_batch().await.unwrap().is_empty());
        let error = sqlx::query_scalar::<_, Option<String>>(
            "SELECT last_error_kind FROM mem_metrics_user_state WHERE user_id = 'active'",
        )
        .fetch_one(pool)
        .await
        .unwrap();
        assert_eq!(error, None);
        let feedback = sqlx::query_scalar::<_, i64>(
            "SELECT value FROM mem_metrics_user_rollups WHERE user_id = 'active' AND family = 'feedback_signal'",
        )
        .fetch_one(pool)
        .await
        .unwrap();
        assert_eq!(feedback, 9);

        manager
            .mark_user_dirty("active", DirtyMask::MEMORY)
            .await
            .unwrap();
        let deactivated = manager.claim_batch().await.unwrap().pop().unwrap();
        sqlx::query("UPDATE mem_user_registry SET status = 'inactive' WHERE user_id = 'active'")
            .execute(pool)
            .await
            .unwrap();
        assert_eq!(
            manager
                .publish_rollups(&deactivated, &[memory_total(66)])
                .await
                .unwrap(),
            Publication::Inactive
        );
        assert_eq!(
            manager.renew_claim(&deactivated).await.unwrap(),
            Renewal::Inactive
        );
        assert_eq!(
            manager
                .record_user_error(&deactivated, "compute_failed")
                .await
                .unwrap(),
            FailureRecord::Inactive
        );

        let router = manager.service.db_router.as_ref().unwrap();
        assert!(router
            .active_user_store("inactive")
            .await
            .unwrap()
            .is_none());
        let status = sqlx::query_scalar::<_, String>(
            "SELECT status FROM mem_user_registry WHERE user_id = 'inactive'",
        )
        .fetch_one(pool)
        .await
        .unwrap();
        assert_eq!(status, "inactive");
    }

    #[tokio::test]
    #[ignore = "requires MatrixOne"]
    async fn database_shared_pool_timeout_ends_a_claimed_batch_and_recovery_drains_it() {
        let (mut manager, context) = database_fixture().await;
        let users: Vec<_> = (0..32)
            .map(|index| format!("shared-fault-{index:02}"))
            .collect();
        for user in &users {
            seed_pending(&manager, user, "active").await;
        }
        // A legacy pending row with an empty mask lets the test hit the
        // publication path without provisioning 32 separate user databases.
        sqlx::query("UPDATE mem_metrics_user_state SET pending_mask = 0")
            .execute(&manager.shared_pool)
            .await
            .unwrap();
        manager.shared_pool = sqlx::mysql::MySqlPoolOptions::new()
            .max_connections(1)
            .acquire_timeout(Duration::from_millis(150))
            .connect(context.shared_db_url())
            .await
            .unwrap();

        let claimed = manager.claim_users(users.clone()).await.unwrap();
        assert_eq!(claimed.len(), users.len());
        let held = manager.shared_pool.acquire().await.unwrap();
        let error = manager.refresh_claimed(claimed).await.unwrap_err();
        assert!(error
            .to_string()
            .contains(&sqlx::Error::PoolTimedOut.to_string()));
        assert_eq!(manager.refresh_stats().publication_attempts_total, 1);
        drop(held);

        let held_claims = sqlx::query_scalar::<_, i64>(
            "SELECT COUNT(*) FROM mem_metrics_user_state WHERE claim_token IS NOT NULL AND last_error_kind IS NULL",
        )
        .fetch_one(&manager.shared_pool)
        .await
        .unwrap();
        assert_eq!(held_claims, users.len() as i64);
        sqlx::query("UPDATE mem_metrics_user_state SET claim_expires_at = ?")
            .bind(Utc::now().naive_utc() - TimeDelta::seconds(1))
            .execute(&manager.shared_pool)
            .await
            .unwrap();
        let reclaimed = manager.claim_users(users.clone()).await.unwrap();
        assert_eq!(reclaimed.len(), users.len());
        manager.refresh_claimed(reclaimed).await.unwrap();
        assert_eq!(
            manager.refresh_stats().publication_attempts_total,
            1 + users.len() as u64
        );
        assert!(manager.claim_batch().await.unwrap().is_empty());

        let router = context.router();
        router.shared_pool().close().await;
        assert!(matches!(
            router.active_user_store(&users[0]).await,
            Err(memoria_storage::router::ActiveUserStoreError::Registry(
                sqlx::Error::PoolClosed
            ))
        ));
    }

    #[tokio::test]
    #[ignore = "requires MatrixOne"]
    async fn database_global_user_pool_pressure_preserves_claims_and_recovers() {
        let (mut manager, ctx) = database_fixture().await;
        // The database fixture creates distinct shared and global user pools.
        // Exercise a real family query on warm stores, independent of schema setup.
        let router = ctx.router();
        let users = ["pressure-a", "pressure-b", "pressure-c", "pressure-d"];
        for id in users {
            router.user_store(id).await.unwrap();
            manager
                .mark_user_dirty(id, DirtyMask::MEMORY)
                .await
                .unwrap();
        }
        manager.batch_size = users.len();
        manager.max_concurrency = 2;
        manager.compute_timeout = Duration::from_secs(60);
        // Leave one eligible user unclaimed to verify admission while the
        // other users exercise saturation after their leases were granted.
        let claims = manager
            .claim_users(users[1..].iter().map(|id| id.to_string()).collect())
            .await
            .unwrap();
        let claimed_count = claims.len();
        assert_eq!(claimed_count, users.len() - 1);

        let pool = router.global_user_pool();
        let mut held = Vec::new();
        for _ in 0..pool.options().get_max_connections() {
            held.push(pool.acquire().await.unwrap());
        }
        assert_eq!(manager.refresh_limits(), (0, 1));
        assert!(manager.claim_batch().await.unwrap().is_empty());
        let error = manager.refresh_claimed(claims).await.unwrap_err();
        assert!(error
            .to_string()
            .contains(&sqlx::Error::PoolTimedOut.to_string()));
        let untouched = sqlx::query_scalar::<_, i64>(
            "SELECT COUNT(*) FROM mem_metrics_user_state WHERE has_pending = 1
             AND claim_token IS NOT NULL AND last_error_kind IS NULL",
        )
        .fetch_one(&manager.shared_pool)
        .await
        .unwrap();
        assert_eq!(untouched, claimed_count as i64);
        assert_eq!(manager.refresh_stats().publication_attempts_total, 0);
        for mut connection in held {
            connection.return_to_pool().await;
        }
        for id in users {
            expire_claim(&manager, id).await;
        }
        let reclaimed = manager.claim_batch().await.unwrap();
        assert_eq!(reclaimed.len(), users.len());
        manager.refresh_claimed(reclaimed).await.unwrap();
        assert_eq!(
            manager.refresh_stats().publication_attempts_total,
            users.len() as u64
        );
        assert!(manager.claim_batch().await.unwrap().is_empty());

        manager
            .mark_user_dirty(users[0], DirtyMask::MEMORY)
            .await
            .unwrap();
        let claims = manager.claim_batch().await.unwrap();
        assert_eq!(claims.len(), 1);
        pool.close().await;
        let error = manager.refresh_claimed(claims).await.unwrap_err();
        assert!(error
            .to_string()
            .contains(&sqlx::Error::PoolClosed.to_string()));
        assert_eq!(manager.refresh_limits(), (0, 1));
    }

    #[tokio::test]
    #[ignore = "requires MatrixOne"]
    async fn database_dirty_writes_do_not_bypass_claim_or_bootstrap_cadence() {
        use std::sync::Arc;
        use std::time::{Duration, Instant};

        let (mut manager, context) = database_fixture().await;
        manager.refresh_interval = Duration::from_millis(100);
        manager.refresh_debounce = Duration::from_secs(30);
        manager.shared_pool = sqlx::mysql::MySqlPoolOptions::new()
            .max_connections(1)
            .connect(context.shared_db_url())
            .await
            .unwrap();
        seed_pending(&manager, "writer", "active").await;
        let held = manager.shared_pool.acquire().await.unwrap();
        let manager = Arc::new(manager);
        let (shutdown, receiver) = tokio::sync::watch::channel(());
        let worker = manager.clone().spawn(receiver);
        tokio::time::timeout(Duration::from_secs(5), async {
            while !manager.refresh_stats().pool_backoff_active {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .unwrap();
        assert_eq!(manager.refresh_stats().claim_passes_total, 0);
        assert_eq!(manager.refresh_stats().bootstrap_passes_total, 0);

        let started = Instant::now();
        drop(held);
        // Let the worker observe the free connection before the writer starts
        // competing for it on every tick. Sustained saturation may skip all ticks.
        tokio::time::timeout(Duration::from_secs(5), async {
            while manager.refresh_stats().claim_passes_total == 0 {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .expect("worker should resume after the shared connection is released");

        let write_until = Instant::now() + Duration::from_millis(500);
        while Instant::now() < write_until {
            manager
                .mark_user_dirty("writer", DirtyMask::MEMORY)
                .await
                .unwrap();
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        shutdown.send(()).unwrap();
        worker.await.unwrap();
        let stats = manager.refresh_stats();
        assert_eq!(stats.bootstrap_passes_total, 1);
        assert!(stats.claim_passes_total >= 1);
        assert!(u128::from(stats.claim_passes_total) <= 1 + started.elapsed().as_millis() / 100);
        assert_eq!(stats.publication_attempts_total, 0);
    }
}
