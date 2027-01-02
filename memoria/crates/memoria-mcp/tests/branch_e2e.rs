use memoria_core::{interfaces::EmbeddingProvider, MemoriaError};
use memoria_embedding::MockEmbedder;
/// Branch end-to-end tests — from the user's perspective.
/// Covers: create, checkout, store, merge, diff, delete, limits, from_snapshot,
///         from_timestamp, multi-user isolation, delete-main protection.
///
/// IMPORTANT: tests that use rollback must run serially (--test-threads=1).
/// Branch-only tests can run in parallel.
///
/// Run: DATABASE_URL=mysql://root:111@localhost:6001/memoria \
///      cargo test -p memoria-mcp --test branch_e2e -- --test-threads=1 --nocapture
mod support;

use chrono::{Duration, Utc};
use memoria_git::GitForDataService;
use memoria_service::MemoryService;
use serde_json::{json, Value};
use sqlx::{mysql::MySqlPool, Row};
use std::sync::Arc;
use uuid::Uuid;

fn test_dim() -> usize {
    std::env::var("EMBEDDING_DIM")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(1024)
}

fn uid() -> String {
    format!("br_{}", &Uuid::new_v4().simple().to_string()[..8])
}
fn bname(suffix: &str) -> String {
    format!("b{}_{suffix}", &Uuid::new_v4().simple().to_string()[..6])
}

struct PickTestEmbedder;

#[async_trait::async_trait]
impl EmbeddingProvider for PickTestEmbedder {
    async fn embed(&self, text: &str) -> Result<Vec<f32>, memoria_core::MemoriaError> {
        let mut v = vec![0.0; test_dim()];
        match text {
            "alpha query" | "alpha branch memory" => v[0] = 1.0,
            "beta branch memory" => {
                v[0] = 0.6;
                v[1] = 0.4;
            }
            _ => v[2] = 1.0,
        }
        Ok(v)
    }

    fn dimension(&self) -> usize {
        test_dim()
    }
}

async fn setup() -> (
    Arc<MemoryService>,
    Arc<GitForDataService>,
    String,
    support::multi_db::McpTestContext,
) {
    let ctx = support::multi_db::setup_mcp_context("branch_e2e", test_dim(), None, None).await;
    (ctx.service(), ctx.git(), uid(), ctx)
}

async fn setup_with_mock_embedder() -> (
    Arc<MemoryService>,
    Arc<GitForDataService>,
    MySqlPool,
    String,
    support::multi_db::McpTestContext,
) {
    let embedder: Option<Arc<dyn EmbeddingProvider>> =
        Some(Arc::new(MockEmbedder::new(test_dim())));
    let ctx =
        support::multi_db::setup_mcp_context("branch_e2e_mock", test_dim(), embedder, None).await;
    let uid = uid();
    let pool = ctx.user_db_pool(&uid).await;
    (ctx.service(), ctx.git(), pool, uid, ctx)
}

async fn setup_with_pick_embedder() -> (
    Arc<MemoryService>,
    Arc<GitForDataService>,
    String,
    support::multi_db::McpTestContext,
) {
    let embedder: Option<Arc<dyn EmbeddingProvider>> = Some(Arc::new(PickTestEmbedder));
    let ctx =
        support::multi_db::setup_mcp_context("branch_e2e_pick", test_dim(), embedder, None).await;
    (ctx.service(), ctx.git(), uid(), ctx)
}

async fn gc(
    name: &str,
    args: Value,
    git: &Arc<GitForDataService>,
    svc: &Arc<MemoryService>,
    uid: &str,
) -> Value {
    memoria_mcp::git_tools::call(name, args, git, svc, uid)
        .await
        .expect(name)
}
async fn store_mem(content: &str, svc: &Arc<MemoryService>, uid: &str) {
    memoria_mcp::tools::call("memory_store", json!({"content": content}), svc, uid)
        .await
        .expect("store");
}
fn text(v: &Value) -> &str {
    v["content"][0]["text"].as_str().unwrap_or("")
}

fn text_json(v: &Value) -> Value {
    serde_json::from_str(text(v)).expect("json text")
}

fn is_pick_not_supported_message(body: &str) -> bool {
    let lower = body.to_lowercase();
    lower.contains("sql parser error")
        && (lower.contains("data branch pick")
            || (lower.contains("near \" pick") && lower.contains("when conflict")))
}

fn pick_result_or_skip(result: Result<Value, MemoriaError>, test_name: &str) -> Option<Value> {
    match result {
        Ok(value) => Some(value),
        Err(err) if is_pick_not_supported_message(&err.to_string()) => {
            eprintln!("⚠️ DATA BRANCH PICK not supported, skipping {test_name}");
            None
        }
        Err(err) => panic!("{test_name}: {err:?}"),
    }
}

// ── 1. Basic workflow: create → checkout → store → checkout main → merge ──────

#[tokio::test]
async fn test_legacy_snapshot_branch_and_rollback_after_subject_migration() {
    let (svc, git, uid, ctx) = setup().await;
    let store = ctx.user_store(&uid).await;
    let pool = ctx.user_db_pool(&uid).await;
    store_mem("historical memory before schema upgrade", &svc, &uid).await;
    // Reconstruct the v0.4 memory schema before taking the historical snapshot.
    sqlx::raw_sql("ALTER TABLE mem_memories DROP INDEX idx_scope_subject_active")
        .execute(&pool)
        .await
        .unwrap();
    sqlx::raw_sql("ALTER TABLE mem_memories DROP COLUMN subject_id")
        .execute(&pool)
        .await
        .unwrap();
    let snapshot = bname("legacy");
    gc(
        "memory_snapshot",
        json!({"name": snapshot}),
        &git,
        &svc,
        &uid,
    )
    .await;
    store.migrate_user().await.unwrap();
    store_mem("current memory after schema upgrade", &svc, &uid).await;
    let branch = bname("legacybranch");
    let result = gc(
        "memory_branch",
        json!({"name": branch, "from_snapshot": snapshot}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(text(&result).contains("Created"), "{result}");
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    let memories = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(memories.len(), 1);
    assert_eq!(
        memories[0].content,
        "historical memory before schema upgrade"
    );
    assert_eq!(memories[0].subject_id, None);
    memoria_mcp::tools::call(
        "memory_store",
        json!({"content":"branch write after migration", "subject_id":"restored-subject"}),
        &svc,
        &uid,
    )
    .await
    .unwrap();
    let memories = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(memories.len(), 2);
    assert_eq!(
        memories
            .iter()
            .find(|m| m.content == "branch write after migration")
            .unwrap()
            .subject_id
            .as_deref(),
        Some("restored-subject")
    );
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);
    gc(
        "memory_rollback",
        json!({"name": snapshot}),
        &git,
        &svc,
        &uid,
    )
    .await;
    let memories = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(memories.len(), 1);
    assert_eq!(
        memories[0].content,
        "historical memory before schema upgrade"
    );
    store_mem("main write after legacy rollback", &svc, &uid).await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);
}

#[tokio::test]
async fn test_legacy_snapshot_branch_migration_failure_does_not_register_clone() {
    let (svc, git, uid, ctx) = setup().await;
    let store = ctx.user_store(&uid).await;
    let pool = ctx.user_db_pool(&uid).await;
    store_mem("keep current memory on migration failure", &svc, &uid).await;
    sqlx::raw_sql("ALTER TABLE mem_memories DROP INDEX idx_scope_subject_active")
        .execute(&pool)
        .await
        .unwrap();
    sqlx::raw_sql("ALTER TABLE mem_memories DROP COLUMN subject_id")
        .execute(&pool)
        .await
        .unwrap();
    // A missing base column must be rejected independently of the best-effort
    // subject index. The current schema remains valid throughout the clone.
    sqlx::raw_sql(
        "ALTER TABLE mem_memories CHANGE COLUMN memory_type historical_type VARCHAR(20) NOT NULL",
    )
    .execute(&pool)
    .await
    .unwrap();
    let snapshot = bname("incompatible");
    gc(
        "memory_snapshot",
        json!({"name":snapshot}),
        &git,
        &svc,
        &uid,
    )
    .await;
    sqlx::raw_sql(
        "ALTER TABLE mem_memories CHANGE COLUMN historical_type memory_type VARCHAR(20) NOT NULL",
    )
    .execute(&pool)
    .await
    .unwrap();
    store.migrate_user().await.unwrap();
    let result = memoria_mcp::git_tools::call(
        "memory_branch",
        json!({"name":"rejected", "from_snapshot":snapshot}),
        &git,
        &svc,
        &uid,
    )
    .await;
    let error = result.expect_err("incompatible clone must not be exposed");
    assert!(
        error.to_string().contains("required column 'memory_type'"),
        "{error}"
    );
    assert!(store.list_branches(&uid).await.unwrap().is_empty());
    let clones: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name LIKE 'br_%'").fetch_one(&pool).await.unwrap();
    assert_eq!(clones, 0, "failed migration must clean up its clone");
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);
}

#[tokio::test]
async fn test_basic_branch_workflow() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("basic");

    store_mem("main memory", &svc, &uid).await;

    // Create + checkout
    let r = gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    assert!(text(&r).contains("Created"), "{}", text(&r));
    let r = gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    assert!(text(&r).contains("Switched"), "{}", text(&r));

    // Store on branch
    store_mem("branch memory", &svc, &uid).await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);

    // Checkout main — branch memory should not appear
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);

    // Merge
    let r = gc("memory_merge", json!({"source": branch}), &git, &svc, &uid).await;
    assert!(
        text(&r).contains("1 new"),
        "expected 1 new, got: {}",
        text(&r)
    );
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);
    println!("✅ basic workflow: {}", text(&r));

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

#[tokio::test]
async fn test_unicode_branch_names_work_with_and_without_snapshot() {
    let (svc, git, uid, ctx) = setup().await;
    let store = ctx.user_store(&uid).await;
    store_mem("main original", &svc, &uid).await;
    gc(
        "memory_snapshot",
        json!({"name":"unicode_branch_source"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    for (name, from_snapshot) in [("实验", false), ("测试", true)] {
        let args = if from_snapshot {
            json!({"name":name, "from_snapshot":"unicode_branch_source"})
        } else {
            json!({"name":name})
        };
        let result = gc("memory_branch", args, &git, &svc, &uid).await;
        assert!(text(&result).contains("Created"), "{result}");
        let branches = store.list_branches(&uid).await.unwrap();
        let (_, physical, _) = branches
            .iter()
            .find(|(display, _, _)| display == name)
            .unwrap();
        assert!(physical.is_ascii(), "{physical}");
        gc("memory_checkout", json!({"name":name}), &git, &svc, &uid).await;
        assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);
        store_mem("branch write", &svc, &uid).await;
        assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);
        gc("memory_checkout", json!({"name":"main"}), &git, &svc, &uid).await;
        assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);
    }
    let branches = store.list_branches(&uid).await.unwrap();
    assert_eq!(branches.len(), 2);
    assert_ne!(
        branches[0].1, branches[1].1,
        "equal sanitized suffixes must not collide"
    );
}

#[tokio::test]
async fn test_existing_unicode_physical_branch_migrates_and_remains_usable() {
    let (svc, git, uid, ctx) = setup().await;
    let store = ctx.user_store(&uid).await;
    let pool = ctx.user_db_pool(&uid).await;
    // Model a real native branch with a legacy Unicode physical name. A plain
    // CREATE TABLE LIKE has no branch lineage and newer MO correctly rejects
    // DATA BRANCH DELETE on it. Clone to ASCII first, then rename: older MO's
    // native clone parser cannot create a Unicode destination directly.
    // Execute native DDL separately: MO 3.0.11's branch parser inspects the
    // original SQL text and cannot handle it inside a multi-statement request.
    for statement in [
        "DATA BRANCH CREATE TABLE br_1234abcd_legacy FROM mem_memories",
        "ALTER TABLE br_1234abcd_legacy RENAME TO `br_1234abcd_实验`",
        "ALTER TABLE `br_1234abcd_实验` DROP INDEX idx_scope_subject_active",
        "ALTER TABLE `br_1234abcd_实验` DROP COLUMN subject_id",
    ] {
        sqlx::raw_sql(statement).execute(&pool).await.unwrap();
    }
    // Validate the historical-clone path, then the startup path for an already
    // registered old table. Neither may reject Unicode physical identifiers.
    store
        .ensure_branch_subject_id("br_1234abcd_实验")
        .await
        .unwrap();
    for statement in [
        "ALTER TABLE `br_1234abcd_实验` DROP INDEX idx_scope_subject_active",
        "ALTER TABLE `br_1234abcd_实验` DROP COLUMN subject_id",
    ] {
        sqlx::raw_sql(statement).execute(&pool).await.unwrap();
    }
    store
        .register_branch(&uid, "已有实验", "br_1234abcd_实验")
        .await
        .unwrap();
    store.migrate_user().await.unwrap();
    gc(
        "memory_checkout",
        json!({"name":"已有实验"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    store_mem("write after legacy Unicode migration", &svc, &uid).await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);
    gc("memory_checkout", json!({"name":"main"}), &git, &svc, &uid).await;
    gc(
        "memory_merge",
        json!({"source":"已有实验"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);
    gc(
        "memory_branch_delete",
        json!({"name":"已有实验"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(store.list_branches(&uid).await.unwrap().is_empty());
    let remaining: i64 = sqlx::query_scalar(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = 'br_1234abcd_实验'",
    )
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(remaining, 0, "native branch deletion must remove the table");
}

#[tokio::test]
async fn test_historical_branch_rejects_all_missing_live_columns_before_registration() {
    // Dropping a fixture starts asynchronous DROP DATABASEs. Keep it alive
    // across cases so cleanup cannot contend with the next column's ALTER.
    let (svc, git, _, ctx) = setup().await;
    for (case, column) in [
        "source_event_ids",
        "observed_at",
        "created_at",
        "embedding",
        "updated_at",
        "extra_metadata",
        "trust_tier",
    ]
    .into_iter()
    .enumerate()
    {
        let uid = uid();
        let store = ctx.user_store(&uid).await;
        let pool = ctx.user_db_pool(&uid).await;
        // Rename rather than remove data; schema is deliberately broken only
        // while taking the snapshot, then restored before the user operation.
        let definition = match column {
            "source_event_ids" => "JSON NOT NULL",
            "observed_at" | "created_at" => "DATETIME(6) NOT NULL",
            "updated_at" => "DATETIME(6)",
            "embedding" => "VECF32(8)",
            "extra_metadata" => "JSON",
            "trust_tier" => "VARCHAR(10) DEFAULT 'T1'",
            _ => unreachable!(),
        };
        // Obtain the actual vector dimension from the test environment.
        let mut vector_type = sqlx::QueryBuilder::<sqlx::MySql>::new("VECF32(");
        vector_type.push(test_dim()).push(")");
        let vector_definition = vector_type.into_sql();
        let definition = if column == "embedding" {
            &vector_definition
        } else {
            definition
        };
        let mut rename =
            sqlx::QueryBuilder::<sqlx::MySql>::new("ALTER TABLE mem_memories CHANGE COLUMN ");
        rename
            .push(column)
            .push(" historical_missing ")
            .push(definition);
        sqlx::raw_sql(&rename.into_sql())
            .execute(&pool)
            .await
            .unwrap();
        // Snapshot names are global. Keep cases distinct even if DB name fragments coincide.
        let snapshot = bname(&format!("missing_column_{case}"));
        let created = gc(
            "memory_snapshot",
            json!({"name": snapshot}),
            &git,
            &svc,
            &uid,
        )
        .await;
        assert!(text(&created).contains("created"), "{column}: {created}");
        let mut restore = sqlx::QueryBuilder::<sqlx::MySql>::new(
            "ALTER TABLE mem_memories CHANGE COLUMN historical_missing ",
        );
        restore.push(column).push(" ").push(definition);
        sqlx::raw_sql(&restore.into_sql())
            .execute(&pool)
            .await
            .unwrap();
        let result = memoria_mcp::git_tools::call(
            "memory_branch",
            json!({"name":"rejected", "from_snapshot": snapshot}),
            &git,
            &svc,
            &uid,
        )
        .await;
        let error = result.expect_err("must reject an incomplete clone before registration");
        assert!(error.to_string().contains(column), "{column}: {error}");
        assert!(store.list_branches(&uid).await.unwrap().is_empty());
        let clones: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name LIKE 'br_%'")
            .fetch_one(&pool).await.unwrap();
        assert_eq!(clones, 0, "{column}: rejected clone must be cleaned");
        store_mem("main remains usable", &svc, &uid).await;
        assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 1);
    }
}

#[tokio::test]
async fn test_merge_accept_alias() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("accept");

    store_mem("main memory", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("branch memory", &svc, &uid).await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let r = gc(
        "memory_merge",
        json!({"source": branch, "strategy": "accept"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(
        text(&r).contains("1 new"),
        "expected 1 new, got: {}",
        text(&r)
    );
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);
    println!("✅ accept alias: {}", text(&r));

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

#[tokio::test]
async fn test_memory_apply_accept_branch_conflict() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("apply_conflict");

    store_mem("shared conflict base", &svc, &uid).await;
    let original = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "shared conflict base")
        .expect("original memory");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    let branch_corrected = svc
        .correct(&uid, &original.memory_id, "branch-side correction")
        .await
        .expect("branch correction");

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let main_corrected = svc
        .correct(&uid, &original.memory_id, "main-side correction")
        .await
        .expect("main correction");

    let diff = gc("memory_diff", json!({"source": branch}), &git, &svc, &uid).await;
    assert!(
        text(&diff).contains("[CONFLICT]"),
        "expected conflict in diff, got: {}",
        text(&diff)
    );

    let applied = gc(
        "memory_apply",
        json!({
            "source": branch,
            "accept_branch_conflicts": [original.memory_id.clone()]
        }),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(
        text(&applied).contains("1 conflicts accepted"),
        "expected one accepted conflict, got: {}",
        text(&applied)
    );

    let active = svc.list_active(&uid, 10).await.unwrap();
    let active_contents: Vec<String> = active.iter().map(|memory| memory.content.clone()).collect();
    assert!(active_contents
        .iter()
        .any(|content| content == "branch-side correction"));
    assert!(!active_contents
        .iter()
        .any(|content| content == "main-side correction"));

    let all_ids: Vec<String> = active
        .iter()
        .map(|memory| memory.memory_id.clone())
        .collect();
    assert!(all_ids.iter().any(|id| id == &branch_corrected.memory_id));
    assert!(!all_ids.iter().any(|id| id == &main_corrected.memory_id));

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

#[tokio::test]
async fn test_merge_replace_updates_conflicting_memory() {
    let (svc, git, pool, uid, ctx) = setup_with_mock_embedder().await;
    let branch = bname("replace");
    let replacement = "branch replacement memory";

    store_mem("shared conflict memory", &svc, &uid).await;
    let original = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "shared conflict memory")
        .expect("original memory");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    let branch_table = ctx
        .user_store(&uid)
        .await
        .list_branches(&uid)
        .await
        .unwrap()
        .into_iter()
        .find(|(name, _, _)| name == &branch)
        .map(|(_, table, _)| table)
        .expect("branch table");

    let branch_memory_id = Uuid::new_v4().simple().to_string();
    let insert_sql = format!(
        "INSERT INTO {branch_table} \
            (memory_id, user_id, memory_type, content, embedding, session_id, \
             source_event_ids, extra_metadata, is_active, superseded_by, \
             trust_tier, initial_confidence, observed_at, created_at, updated_at) \
         SELECT ?, user_id, memory_type, ?, embedding, session_id, \
                source_event_ids, extra_metadata, is_active, superseded_by, \
                trust_tier, initial_confidence, observed_at, created_at, updated_at \
         FROM mem_memories WHERE memory_id = ?"
    );
    sqlx::query(&insert_sql)
        .bind(&branch_memory_id)
        .bind(replacement)
        .bind(&original.memory_id)
        .execute(&pool)
        .await
        .expect("insert conflicting branch row");

    let r = gc(
        "memory_merge",
        json!({"source": branch, "strategy": "replace"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(
        text(&r).contains("1 replaced"),
        "expected one replacement, got: {}",
        text(&r)
    );

    let active = svc.list_active(&uid, 10).await.unwrap();
    assert!(
        active.iter().any(|memory| memory.content == replacement),
        "replacement content should be visible in main"
    );
    let row = sqlx::query("SELECT content FROM mem_memories WHERE memory_id = ?")
        .bind(&original.memory_id)
        .fetch_one(&pool)
        .await
        .expect("main row after replace");
    assert_eq!(
        row.try_get::<String, _>("content").unwrap(),
        replacement,
        "main row should be updated without NULL content"
    );

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 2. memory_diff shows new/modified before merge ────────────────────────────

#[tokio::test]
async fn test_diff_before_merge() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("diff");

    store_mem("shared memory", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("branch-only A", &svc, &uid).await;
    store_mem("branch-only B", &svc, &uid).await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let r = gc("memory_diff", json!({"source": branch}), &git, &svc, &uid).await;
    let t = text(&r);
    assert!(t.contains("[new]"), "expected '[new]' entries, got: {t}");
    assert!(
        t.contains("branch-only A") && t.contains("branch-only B"),
        "both branch memories should appear in diff, got: {t}"
    );
    println!("✅ diff: {t}");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 3. diff on branch with no changes returns "No changes" ───────────────────

#[tokio::test]
async fn test_diff_no_changes() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("nochange");

    store_mem("existing memory", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    // Don't add anything on branch

    let r = gc("memory_diff", json!({"source": branch}), &git, &svc, &uid).await;
    assert!(text(&r).contains("No changes"), "got: {}", text(&r));
    println!("✅ diff no changes: {}", text(&r));

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

#[tokio::test]
async fn test_pick_key_list_into_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("pick_keys");

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("branch alpha", &svc, &uid).await;
    store_mem("branch beta", &svc, &uid).await;

    let branch_memories = svc.list_active(&uid, 10).await.unwrap();
    let alpha_id = branch_memories
        .iter()
        .find(|memory| memory.content == "branch alpha")
        .expect("alpha memory")
        .memory_id
        .clone();

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {"type": "key_list", "keys": [alpha_id]},
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_key_list_into_main",
    ) else {
        return;
    };
    assert!(text(&r).contains("Picked 1 change"), "{}", text(&r));

    let main_memories = svc.list_active(&uid, 10).await.unwrap();
    assert!(main_memories
        .iter()
        .any(|memory| memory.content == "branch alpha"));
    assert!(!main_memories
        .iter()
        .any(|memory| memory.content == "branch beta"));
}

#[tokio::test]
async fn test_pick_key_list_dry_run_returns_preview() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("pick_keys_preview");

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("branch alpha", &svc, &uid).await;

    let alpha_id = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "branch alpha")
        .expect("alpha memory")
        .memory_id;

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {"type": "key_list", "keys": [alpha_id]},
                "dry_run": {
                    "limit": 1,
                    "include_content_preview": true,
                    "include_scores": true
                }
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_key_list_dry_run_returns_preview",
    ) else {
        return;
    };
    let body = text_json(&r);
    assert_eq!(body["dry_run"].as_bool(), Some(true), "{body}");
    assert_eq!(
        body["summary"]["candidate_count"].as_u64(),
        Some(1),
        "{body}"
    );
    let candidate = &body["candidates"][0];
    assert_eq!(
        candidate["content_preview"].as_str(),
        Some("branch alpha"),
        "{body}"
    );
    assert!(candidate.get("score").is_none(), "{body}");
    assert!(candidate.get("embedding").is_none(), "{body}");

    let main_memories = svc.list_active(&uid, 10).await.unwrap();
    assert!(!main_memories
        .iter()
        .any(|memory| memory.content == "branch alpha"));
}

#[tokio::test]
async fn test_pick_key_list_into_target_branch() {
    let (svc, git, uid, ctx) = setup().await;
    let source = bname("pick_src");
    let target = bname("pick_dst");

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": source}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": source}), &git, &svc, &uid).await;
    store_mem("source only memory", &svc, &uid).await;
    let source_only_id = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "source only memory")
        .expect("source memory")
        .memory_id;

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    gc("memory_branch", json!({"name": target}), &git, &svc, &uid).await;

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": source,
                "target": target,
                "selector": {"type": "key_list", "keys": [source_only_id]},
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_key_list_into_target_branch",
    ) else {
        return;
    };
    assert!(text(&r).contains("into '"), "{}", text(&r));

    gc("memory_checkout", json!({"name": target}), &git, &svc, &uid).await;
    assert!(svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .iter()
        .any(|memory| memory.content == "source only memory"));

    gc(
        "memory_branch_delete",
        json!({"name": target}),
        &git,
        &svc,
        &uid,
    )
    .await;
    gc(
        "memory_branch_delete",
        json!({"name": source}),
        &git,
        &svc,
        &uid,
    )
    .await;
    let _ = ctx;
}

#[tokio::test]
async fn test_pick_snapshot_range_into_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("pick_snap");
    let snap_before = format!("pick_before_{}", &Uuid::new_v4().simple().to_string()[..6]);
    let snap_after = format!("pick_after_{}", &Uuid::new_v4().simple().to_string()[..6]);

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    gc(
        "memory_snapshot",
        json!({"name": snap_before}),
        &git,
        &svc,
        &uid,
    )
    .await;
    store_mem("snapshot-ranged memory", &svc, &uid).await;
    gc(
        "memory_snapshot",
        json!({"name": snap_after}),
        &git,
        &svc,
        &uid,
    )
    .await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {
                    "type": "snapshot_range",
                    "from_snapshot": snap_before,
                    "to_snapshot": snap_after
                },
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_snapshot_range_into_main",
    ) else {
        return;
    };
    assert!(text(&r).contains("snapshot range"), "{}", text(&r));
    assert!(svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .iter()
        .any(|memory| memory.content == "snapshot-ranged memory"));
}

#[tokio::test]
async fn test_pick_snapshot_range_dry_run_returns_preview() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("pick_snap_preview");
    let snap_before = format!("pick_before_{}", &Uuid::new_v4().simple().to_string()[..6]);
    let snap_after = format!("pick_after_{}", &Uuid::new_v4().simple().to_string()[..6]);

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    gc(
        "memory_snapshot",
        json!({"name": snap_before}),
        &git,
        &svc,
        &uid,
    )
    .await;
    store_mem("snapshot-ranged memory", &svc, &uid).await;
    gc(
        "memory_snapshot",
        json!({"name": snap_after}),
        &git,
        &svc,
        &uid,
    )
    .await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {
                    "type": "snapshot_range",
                    "from_snapshot": snap_before,
                    "to_snapshot": snap_after
                },
                "dry_run": {
                    "limit": 1,
                    "include_content_preview": true,
                    "include_scores": true
                }
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_snapshot_range_dry_run_returns_preview",
    ) else {
        return;
    };
    let body = text_json(&r);
    assert_eq!(body["dry_run"].as_bool(), Some(true), "{body}");
    assert_eq!(
        body["summary"]["candidate_count"].as_u64(),
        Some(1),
        "{body}"
    );
    let candidate = &body["candidates"][0];
    assert_eq!(
        candidate["content_preview"].as_str(),
        Some("snapshot-ranged memory"),
        "{body}"
    );
    assert!(candidate.get("score").is_none(), "{body}");
    assert!(candidate.get("embedding").is_none(), "{body}");

    let active = svc.list_active(&uid, 10).await.unwrap();
    assert!(!active
        .iter()
        .any(|memory| memory.content == "snapshot-ranged memory"));
}

#[tokio::test]
async fn test_pick_snapshot_range_dry_run_skips_rows_identical_in_target() {
    let (svc, git, pool, uid, ctx) = setup_with_mock_embedder().await;
    let branch = bname("pick_snap_same_target");
    let snap_before = format!("pick_before_{}", &Uuid::new_v4().simple().to_string()[..6]);
    let snap_after = format!("pick_after_{}", &Uuid::new_v4().simple().to_string()[..6]);

    store_mem("shared seed", &svc, &uid).await;
    let original = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "shared seed")
        .expect("original");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    let branch_table = ctx
        .user_store(&uid)
        .await
        .list_branches(&uid)
        .await
        .unwrap()
        .into_iter()
        .find(|(name, _, _)| name == &branch)
        .map(|(_, table, _)| table)
        .expect("branch table");
    gc(
        "memory_snapshot",
        json!({"name": snap_before}),
        &git,
        &svc,
        &uid,
    )
    .await;
    sqlx::query(&format!(
        "UPDATE {branch_table} SET content = ? WHERE memory_id = ?"
    ))
    .bind("branch updated content")
    .bind(&original.memory_id)
    .execute(&pool)
    .await
    .expect("update branch");
    gc(
        "memory_snapshot",
        json!({"name": snap_after}),
        &git,
        &svc,
        &uid,
    )
    .await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    sqlx::query("UPDATE mem_memories SET content = ? WHERE memory_id = ?")
        .bind("branch updated content")
        .bind(&original.memory_id)
        .execute(&pool)
        .await
        .expect("update main");

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {
                    "type": "snapshot_range",
                    "from_snapshot": snap_before,
                    "to_snapshot": snap_after
                },
                "dry_run": {
                    "limit": 10,
                    "include_content_preview": true
                }
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_snapshot_range_dry_run_skips_rows_identical_in_target",
    ) else {
        return;
    };
    let body = text_json(&r);
    assert_eq!(body["dry_run"].as_bool(), Some(true), "{body}");
    assert_eq!(
        body["summary"]["candidate_count"].as_u64(),
        Some(0),
        "{body}"
    );
    assert_eq!(
        body["summary"]["conflict_count"].as_u64(),
        Some(0),
        "{body}"
    );
    assert_eq!(body["summary"]["would_apply"].as_u64(), Some(0), "{body}");
    assert_eq!(
        body["candidates"].as_array().map(Vec::len),
        Some(0),
        "{body}"
    );
}

#[tokio::test]
async fn test_pick_retrieve_top_k_on_changed_rows() {
    let (svc, git, uid, _ctx) = setup_with_pick_embedder().await;
    let branch = bname("pick_retrieve");

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("alpha branch memory", &svc, &uid).await;
    store_mem("beta branch memory", &svc, &uid).await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {"type": "retrieve", "query": "alpha query", "top_k": 1},
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_retrieve_top_k_on_changed_rows",
    ) else {
        return;
    };
    assert!(text(&r).contains("top 1"), "{}", text(&r));

    let main_memories = svc.list_active(&uid, 10).await.unwrap();
    assert!(main_memories
        .iter()
        .any(|memory| memory.content == "alpha branch memory"));
    assert!(!main_memories
        .iter()
        .any(|memory| memory.content == "beta branch memory"));
}

#[tokio::test]
async fn test_pick_retrieve_dry_run_respects_min_score() {
    let (svc, git, uid, _ctx) = setup_with_pick_embedder().await;
    let branch = bname("pick_preview");

    store_mem("main seed", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("alpha branch memory", &svc, &uid).await;
    store_mem("beta branch memory", &svc, &uid).await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "selector": {
                    "type": "retrieve",
                    "query": "alpha query",
                    "top_k": 2,
                    "min_score": 0.6
                },
                "dry_run": {
                    "limit": 1,
                    "include_content_preview": true,
                    "include_scores": true
                }
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_retrieve_dry_run_respects_min_score",
    ) else {
        return;
    };
    let body = text_json(&r);
    assert_eq!(
        body["dry_run"].as_bool(),
        Some(true),
        "dry_run body: {body}"
    );
    assert_eq!(
        body["summary"]["candidate_count"].as_u64(),
        Some(1),
        "{body}"
    );
    assert_eq!(body["summary"]["shown_count"].as_u64(), Some(1), "{body}");
    assert_eq!(body["summary"]["would_apply"].as_u64(), Some(1), "{body}");
    assert_eq!(body["page"]["has_more"].as_bool(), Some(false), "{body}");
    let candidate = &body["candidates"][0];
    assert_eq!(
        candidate["content_preview"].as_str(),
        Some("alpha branch memory"),
        "{body}"
    );
    assert!(candidate.get("score").is_some(), "{body}");
    assert!(candidate.get("embedding").is_none(), "{body}");

    let main_memories = svc.list_active(&uid, 10).await.unwrap();
    assert!(!main_memories
        .iter()
        .any(|memory| memory.content == "alpha branch memory"));
    assert!(!main_memories
        .iter()
        .any(|memory| memory.content == "beta branch memory"));
}

#[tokio::test]
async fn test_pick_fail_and_skip_conflicts() {
    let (svc, git, pool, uid, ctx) = setup_with_mock_embedder().await;
    let branch = bname("pick_conflict");

    store_mem("shared conflict seed", &svc, &uid).await;
    let original = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "shared conflict seed")
        .expect("original");
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    let branch_table = ctx
        .user_store(&uid)
        .await
        .list_branches(&uid)
        .await
        .unwrap()
        .into_iter()
        .find(|(name, _, _)| name == &branch)
        .map(|(_, table, _)| table)
        .expect("branch table");

    sqlx::query(&format!(
        "UPDATE {branch_table} SET content = ? WHERE memory_id = ?"
    ))
    .bind("branch conflict content")
    .bind(&original.memory_id)
    .execute(&pool)
    .await
    .expect("update branch");
    sqlx::query("UPDATE mem_memories SET content = ? WHERE memory_id = ?")
        .bind("main conflict content")
        .bind(&original.memory_id)
        .execute(&pool)
        .await
        .expect("update main");

    let fail = memoria_mcp::git_tools::call(
        "memory_pick",
        json!({
            "source": branch,
            "strategy": "fail",
            "selector": {"type": "key_list", "keys": [original.memory_id.clone()]},
        }),
        &git,
        &svc,
        &uid,
    )
    .await;
    if fail
        .as_ref()
        .err()
        .is_some_and(|err| is_pick_not_supported_message(&err.to_string()))
    {
        eprintln!("⚠️ DATA BRANCH PICK not supported, skipping test_pick_fail_and_skip_conflicts");
        return;
    }
    assert!(fail.is_err(), "fail strategy should reject conflicts");

    let Some(skip) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "strategy": "skip",
                "selector": {"type": "key_list", "keys": [original.memory_id.clone()]},
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_fail_and_skip_conflicts",
    ) else {
        return;
    };
    assert!(text(&skip).contains("1 skipped"), "{}", text(&skip));

    let row = sqlx::query("SELECT content FROM mem_memories WHERE memory_id = ?")
        .bind(&original.memory_id)
        .fetch_one(&pool)
        .await
        .expect("main row");
    assert_eq!(
        row.try_get::<String, _>("content").unwrap(),
        "main conflict content"
    );
}

#[tokio::test]
async fn test_pick_dry_run_fail_conflict_sets_would_abort() {
    let (svc, git, pool, uid, ctx) = setup_with_mock_embedder().await;
    let branch = bname("pick_conflict_preview");

    store_mem("shared conflict seed", &svc, &uid).await;
    let original = svc
        .list_active(&uid, 10)
        .await
        .unwrap()
        .into_iter()
        .find(|memory| memory.content == "shared conflict seed")
        .expect("original");
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    let branch_table = ctx
        .user_store(&uid)
        .await
        .list_branches(&uid)
        .await
        .unwrap()
        .into_iter()
        .find(|(name, _, _)| name == &branch)
        .map(|(_, table, _)| table)
        .expect("branch table");

    sqlx::query(&format!(
        "UPDATE {branch_table} SET content = ? WHERE memory_id = ?"
    ))
    .bind("branch conflict content")
    .bind(&original.memory_id)
    .execute(&pool)
    .await
    .expect("update branch");
    sqlx::query("UPDATE mem_memories SET content = ? WHERE memory_id = ?")
        .bind("main conflict content")
        .bind(&original.memory_id)
        .execute(&pool)
        .await
        .expect("update main");

    let Some(r) = pick_result_or_skip(
        memoria_mcp::git_tools::call(
            "memory_pick",
            json!({
                "source": branch,
                "strategy": "fail",
                "selector": {"type": "key_list", "keys": [original.memory_id.clone()]},
                "dry_run": {
                    "limit": 1,
                    "include_content_preview": true,
                    "include_scores": true
                }
            }),
            &git,
            &svc,
            &uid,
        )
        .await,
        "test_pick_dry_run_fail_conflict_sets_would_abort",
    ) else {
        return;
    };
    let body = text_json(&r);
    assert_eq!(body["dry_run"].as_bool(), Some(true), "{body}");
    assert_eq!(
        body["summary"]["conflict_count"].as_u64(),
        Some(1),
        "{body}"
    );
    assert_eq!(
        body["summary"]["would_abort"].as_bool(),
        Some(true),
        "{body}"
    );
    assert_eq!(body["summary"]["would_apply"].as_u64(), Some(0), "{body}");
    assert_eq!(
        body["candidates"][0]["status"].as_str(),
        Some("conflict"),
        "{body}"
    );
}

// ── 4. Cannot delete main ─────────────────────────────────────────────────────

#[tokio::test]
async fn test_cannot_delete_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let r = gc(
        "memory_branch_delete",
        json!({"name": "main"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(text(&r).contains("Cannot delete main"), "got: {}", text(&r));
    println!("✅ cannot delete main: {}", text(&r));
}

// ── 5. Delete nonexistent branch returns error message ───────────────────────

#[tokio::test]
async fn test_delete_nonexistent_branch() {
    let (svc, git, uid, _ctx) = setup().await;
    let r = gc(
        "memory_branch_delete",
        json!({"name": "no_such_branch_xyz"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(text(&r).contains("not found"), "got: {}", text(&r));
    assert_eq!(r["isError"], true);
    println!("✅ delete nonexistent: {}", text(&r));
}

// ── 6. Checkout nonexistent branch returns error ──────────────────────────────

#[tokio::test]
async fn test_checkout_nonexistent_branch() {
    let (svc, git, uid, _ctx) = setup().await;
    let result = memoria_mcp::git_tools::call(
        "memory_checkout",
        json!({"name": "ghost_branch"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(result.is_err(), "should error on missing branch");
    println!("✅ checkout nonexistent → error");
}

#[tokio::test]
async fn test_merge_unknown_strategy_rejected() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("badmerge");

    store_mem("main memory", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;

    let result = memoria_mcp::git_tools::call(
        "memory_merge",
        json!({"source": branch, "strategy": "bogus"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(result.is_err(), "unknown merge strategy should error");
    println!("✅ unknown merge strategy rejected");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 7. Duplicate active branch name rejected; deleted names may be reused ────

#[tokio::test]
async fn test_duplicate_branch_name_rejected() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("dup");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;

    // Same name again → rejected
    let r = gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    assert!(text(&r).contains("already exists"), "got: {}", text(&r));
    assert_eq!(r["isError"], true);
    println!("✅ duplicate rejected: {}", text(&r));

    // Delete then try same name → allowed again
    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
    let r2 = gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    assert!(
        text(&r2).contains("Created"),
        "should allow reuse of deleted name, got: {}",
        text(&r2)
    );
    println!("✅ deleted name reuse allowed: {}", text(&r2));
}

fn branch_timestamp(offset: Duration) -> String {
    (Utc::now() + offset)
        .format("%Y-%m-%d %H:%M:%S")
        .to_string()
}

// ── 8. from_snapshot + from_timestamp mutual exclusion ───────────────────────

#[tokio::test]
async fn test_branch_from_snapshot_and_timestamp_exclusive() {
    let (svc, git, uid, _ctx) = setup().await;
    let r = gc(
        "memory_branch",
        json!({
            "name": "x",
            "from_snapshot": "snap1",
            "from_timestamp": branch_timestamp(Duration::minutes(-1))
        }),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(text(&r).contains("not both"), "got: {}", text(&r));
    println!("✅ mutual exclusion: {}", text(&r));
}

// ── 9. from_timestamp future rejected ────────────────────────────────────────

#[tokio::test]
async fn test_branch_from_timestamp_future_rejected() {
    let (svc, git, uid, _ctx) = setup().await;
    let r = gc(
        "memory_branch",
        json!({"name": bname("fut"), "from_timestamp": branch_timestamp(Duration::hours(1))}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(text(&r).contains("future"), "got: {}", text(&r));
    println!("✅ future timestamp rejected: {}", text(&r));
}

// ── 10. from_timestamp too old rejected ──────────────────────────────────────

#[tokio::test]
async fn test_branch_from_timestamp_too_old_rejected() {
    let (svc, git, uid, _ctx) = setup().await;
    let r = gc(
        "memory_branch",
        json!({"name": bname("old"), "from_timestamp": branch_timestamp(Duration::minutes(-31))}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(text(&r).contains("30 minutes"), "got: {}", text(&r));
    println!("✅ too-old timestamp rejected: {}", text(&r));
}

// ── 11. from_timestamp invalid format rejected ────────────────────────────────

#[tokio::test]
async fn test_branch_from_timestamp_invalid_format() {
    let (svc, git, uid, _ctx) = setup().await;
    let result = memoria_mcp::git_tools::call(
        "memory_branch",
        json!({"name": bname("fmt"), "from_timestamp": "not-a-date"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(result.is_err(), "invalid format should error");
    println!("✅ invalid timestamp format → error");
}

// ── 12. Active branch resets to main after branch delete ─────────────────────

#[tokio::test]
async fn test_active_branch_resets_on_delete() {
    let (svc, git, uid, ctx) = setup().await;
    let branch = bname("reset");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Verify we're on branch
    let sql = ctx.user_store(&uid).await;
    let active = sql.active_table(&uid).await.unwrap();
    assert_ne!(active, sql.t("mem_memories"), "should be on branch table");

    // Delete branch while checked out
    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;

    let active_branch = sql.active_branch_name(&uid).await.unwrap();
    assert_eq!(
        active_branch, "main",
        "stored active branch should reset to main after delete"
    );

    // Should auto-reset to main
    let active = sql.active_table(&uid).await.unwrap();
    assert_eq!(
        active,
        sql.t("mem_memories"),
        "should reset to main after branch delete"
    );
    println!("✅ active branch reset to main after delete");
}

// ── 13. Multi-user: branches are per-user ────────────────────────────────────

#[tokio::test]
async fn test_multiuser_branch_isolation() {
    let (svc, git, _, _ctx) = setup().await;
    let uid_a = uid();
    let uid_b = uid();
    let branch_a = bname("ua");
    let branch_b = bname("ub");

    // User A creates branch and stores memory
    store_mem("A main", &svc, &uid_a).await;
    gc(
        "memory_branch",
        json!({"name": branch_a}),
        &git,
        &svc,
        &uid_a,
    )
    .await;
    gc(
        "memory_checkout",
        json!({"name": branch_a}),
        &git,
        &svc,
        &uid_a,
    )
    .await;
    store_mem("A branch memory", &svc, &uid_a).await;

    // User B creates their own branch
    store_mem("B main", &svc, &uid_b).await;
    gc(
        "memory_branch",
        json!({"name": branch_b}),
        &git,
        &svc,
        &uid_b,
    )
    .await;
    gc(
        "memory_checkout",
        json!({"name": branch_b}),
        &git,
        &svc,
        &uid_b,
    )
    .await;
    store_mem("B branch memory", &svc, &uid_b).await;

    // A's branch list should not contain B's branch
    let r_a = gc("memory_branches", json!({}), &git, &svc, &uid_a).await;
    assert!(text(&r_a).contains(&branch_a), "A should see own branch");
    assert!(
        !text(&r_a).contains(&branch_b),
        "A should not see B's branch"
    );

    // B's memories should not appear in A's retrieval
    let a_mems = svc.list_active(&uid_a, 10).await.unwrap();
    assert!(!a_mems.iter().any(|m| m.content == "B branch memory"));
    println!(
        "✅ multiuser isolation: A sees {} memories, B's data not visible",
        a_mems.len()
    );

    // Cleanup
    gc(
        "memory_checkout",
        json!({"name": "main"}),
        &git,
        &svc,
        &uid_a,
    )
    .await;
    gc(
        "memory_checkout",
        json!({"name": "main"}),
        &git,
        &svc,
        &uid_b,
    )
    .await;
    gc(
        "memory_branch_delete",
        json!({"name": branch_a}),
        &git,
        &svc,
        &uid_a,
    )
    .await;
    gc(
        "memory_branch_delete",
        json!({"name": branch_b}),
        &git,
        &svc,
        &uid_b,
    )
    .await;
}

// ── 14. memory_branches shows active marker ───────────────────────────────────

#[tokio::test]
async fn test_branches_list_shows_active_marker() {
    let (svc, git, uid, _ctx) = setup().await;
    let b1 = bname("list1");
    let b2 = bname("list2");

    gc("memory_branch", json!({"name": b1}), &git, &svc, &uid).await;
    gc("memory_branch", json!({"name": b2}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": b1}), &git, &svc, &uid).await;

    let r = gc("memory_branches", json!({}), &git, &svc, &uid).await;
    let t = text(&r);
    assert!(t.contains(&b1), "b1 should appear");
    assert!(t.contains(&b2), "b2 should appear");
    assert!(t.contains("← active"), "active marker should appear");
    // b1 should be marked active, b2 should not
    let b1_line = t.lines().find(|l| l.contains(&b1)).unwrap_or("");
    assert!(
        b1_line.contains("← active"),
        "b1 should be active, got: {b1_line}"
    );
    println!("✅ branches list with active marker:\n{t}");

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    gc(
        "memory_branch_delete",
        json!({"name": b1}),
        &git,
        &svc,
        &uid,
    )
    .await;
    gc(
        "memory_branch_delete",
        json!({"name": b2}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 15. Merge idempotent: second merge adds 0 new memories ───────────────────

#[tokio::test]
async fn test_merge_idempotent() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("idem");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("idempotent memory", &svc, &uid).await;
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let r1 = gc("memory_merge", json!({"source": branch}), &git, &svc, &uid).await;
    assert!(text(&r1).contains("1 new"), "first merge: {}", text(&r1));

    let r2 = gc("memory_merge", json!({"source": branch}), &git, &svc, &uid).await;
    assert!(
        text(&r2).contains("0 new"),
        "second merge should be 0: {}",
        text(&r2)
    );
    println!("✅ merge idempotent: {}", text(&r2));

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 16. Merge nonexistent branch errors ──────────────────────────────────────

#[tokio::test]
async fn test_merge_nonexistent_branch_errors() {
    let (svc, git, uid, _ctx) = setup().await;
    let result = memoria_mcp::git_tools::call(
        "memory_merge",
        json!({"source": "ghost_branch_xyz"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(result.is_err(), "should error");
    println!("✅ merge nonexistent → error");
}

// ── 17. diff on nonexistent branch errors ────────────────────────────────────

#[tokio::test]
async fn test_diff_nonexistent_branch_errors() {
    let (svc, git, uid, _ctx) = setup().await;
    let result = memoria_mcp::git_tools::call(
        "memory_diff",
        json!({"source": "ghost_xyz"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    assert!(result.is_err(), "should error");
    println!("✅ diff nonexistent → error");
}

// ── 18. Branch name sanitization (special chars) ─────────────────────────────

#[tokio::test]
async fn test_branch_name_sanitization() {
    let (svc, git, uid, _ctx) = setup().await;
    // Name with spaces/dashes — should be sanitized and created successfully
    let r = gc(
        "memory_branch",
        json!({"name": "my-branch name!"}),
        &git,
        &svc,
        &uid,
    )
    .await;
    // Either created or rejected — must not panic
    println!("✅ special chars branch name: {}", text(&r));
    // Cleanup if created
    gc(
        "memory_branch_delete",
        json!({"name": "my-branch name!"}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 19. diff validates all returned fields ────────────────────────────────────

#[tokio::test]
async fn test_diff_fields_complete() {
    let (svc, git, uid, ctx) = setup().await;
    let branch = bname("fields");

    store_mem("existing on main", &svc, &uid).await;
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Store with specific memory_type
    memoria_mcp::tools::call(
        "memory_store",
        json!({"content": "profile memory on branch", "memory_type": "profile"}),
        &svc,
        &uid,
    )
    .await
    .expect("store");

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    // Use GitForDataService directly to check DiffRow fields
    let sql = ctx.user_store(&uid).await;
    let branches = sql.list_branches(&uid).await.unwrap();
    let table = branches
        .iter()
        .find(|(n, _, _)| n == &branch)
        .map(|(_, t, _)| t.clone())
        .unwrap();
    let user_git = GitForDataService::new(
        sql.pool().clone(),
        sql.database_name().expect("user db name").to_string(),
    );

    let rows = user_git
        .diff_branch_rows(&table, "mem_memories", &uid, 50)
        .await
        .unwrap();
    // data branch diff is account-level (no user_id filter), find our specific row
    let our_row = rows
        .iter()
        .find(|r| r.content == "profile memory on branch")
        .expect("our branch memory should appear in diff");
    assert_eq!(our_row.flag, "INSERT", "new memory should be INSERT");
    assert!(!our_row.memory_id.is_empty(), "memory_id must not be empty");
    assert_eq!(our_row.memory_type, "profile");
    println!(
        "✅ diff fields: flag={}, memory_type={}, content={}",
        our_row.flag, our_row.memory_type, our_row.content
    );

    // Native count >= 1 (may include other users' changes)
    let count = user_git
        .diff_branch_count(&table, "mem_memories", &uid)
        .await
        .unwrap();
    assert!(count >= 1, "native diff count should be at least 1");
    println!("✅ native diff count = {count}");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 20. diff limit truncation ─────────────────────────────────────────────────

#[tokio::test]
async fn test_diff_limit_truncation() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("trunc");

    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    for i in 0..5 {
        store_mem(&format!("branch memory {i}"), &svc, &uid).await;
    }
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    // limit=2 should truncate
    let r = gc(
        "memory_diff",
        json!({"source": branch, "limit": 2}),
        &git,
        &svc,
        &uid,
    )
    .await;
    let t = text(&r);
    assert!(
        t.contains("showing 2/5") || t.contains("showing 2/"),
        "expected truncation note, got: {t}"
    );
    println!("✅ diff truncation: {t}");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 21. diff count (native LCA) vs rows (native LCA) consistency ─────────────
// Both use native `data branch diff`. The sqlx patch maps MatrixOne's 0xf1 JSON
// type code to Blob, allowing result set decoding.
// count uses `output count`, rows use `output limit N`.

#[tokio::test]
async fn test_diff_native_count_vs_join_rows() {
    let (svc, git, uid, ctx) = setup().await;
    let branch = bname("countvsrows");

    // Store 2 memories on main
    store_mem("memory X", &svc, &uid).await;
    store_mem("memory Y", &svc, &uid).await;

    // Create branch (inherits both)
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Add 1 new memory on branch
    store_mem("memory Z (branch only)", &svc, &uid).await;

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;

    let sql = ctx.user_store(&uid).await;
    let branches = sql.list_branches(&uid).await.unwrap();
    let table = branches
        .iter()
        .find(|(n, _, _)| n == &branch)
        .map(|(_, t, _)| t.clone())
        .unwrap();
    let user_git = GitForDataService::new(
        sql.pool().clone(),
        sql.database_name().expect("user db name").to_string(),
    );

    // Native count: >= 1 (account-level, may include other users)
    let count = user_git
        .diff_branch_count(&table, "mem_memories", &uid)
        .await
        .unwrap();
    assert!(count >= 1, "native LCA diff count should be at least 1");

    // Find our specific row
    let rows = user_git
        .diff_branch_rows(&table, "mem_memories", &uid, 50)
        .await
        .unwrap();
    let our_row = rows
        .iter()
        .find(|r| r.content == "memory Z (branch only)")
        .expect("our branch memory should appear in diff");
    assert_eq!(our_row.flag, "INSERT");

    println!("✅ native count={count}, found our INSERT row — native LCA diff works");
    println!("ℹ️  diff is account-level (no user_id filter), count includes all users' changes");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 22. correct on branch does NOT affect main ───────────────────────────────

#[tokio::test]
async fn test_correct_on_branch_isolated_from_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("correctiso");

    // Store on main
    store_mem("original fact", &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(main_mems.len(), 1);
    let original_id = main_mems[0].memory_id.clone();

    // Create branch (inherits the memory)
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Correct on branch
    let r = memoria_mcp::tools::call(
        "memory_correct",
        json!({"memory_id": original_id, "new_content": "corrected on branch"}),
        &svc,
        &uid,
    )
    .await
    .expect("correct on branch");
    let t = text(&r);
    assert!(t.contains("corrected on branch"), "correct response: {t}");

    // Branch should show corrected content
    let branch_mems = svc.list_active(&uid, 10).await.unwrap();
    assert!(
        branch_mems
            .iter()
            .any(|m| m.content == "corrected on branch"),
        "branch should have corrected memory"
    );
    assert!(
        !branch_mems
            .iter()
            .any(|m| m.content == "original fact" && m.is_active),
        "original should be deactivated on branch"
    );

    // Switch to main — original should still be there, untouched
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert!(
        main_mems.iter().any(|m| m.content == "original fact"),
        "main should still have original fact, got: {:?}",
        main_mems.iter().map(|m| &m.content).collect::<Vec<_>>()
    );
    assert!(
        !main_mems.iter().any(|m| m.content == "corrected on branch"),
        "main should NOT have branch correction"
    );
    println!("✅ correct on branch isolated from main");

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 23. purge on branch does NOT affect main ─────────────────────────────────

#[tokio::test]
async fn test_purge_on_branch_isolated_from_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("purgeiso");

    // Store on main
    store_mem("keep this memory", &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(main_mems.len(), 1);
    let mid = main_mems[0].memory_id.clone();

    // Create branch, checkout
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Purge on branch
    memoria_mcp::tools::call("memory_purge", json!({"memory_id": mid}), &svc, &uid)
        .await
        .expect("purge on branch");

    // Branch should be empty
    let branch_mems = svc.list_active(&uid, 10).await.unwrap();
    assert!(
        !branch_mems.iter().any(|m| m.content == "keep this memory"),
        "memory should be purged on branch"
    );

    // Switch to main — memory should still be there
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert!(
        main_mems.iter().any(|m| m.content == "keep this memory"),
        "main should still have the memory, got: {:?}",
        main_mems.iter().map(|m| &m.content).collect::<Vec<_>>()
    );
    println!("✅ purge on branch isolated from main");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 24. purge_by_topic on branch does NOT affect main ────────────────────────

#[tokio::test]
async fn test_purge_by_topic_on_branch_isolated_from_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("topiciso");

    // Store on main
    store_mem("important database config", &svc, &uid).await;
    store_mem("important cache config", &svc, &uid).await;
    assert_eq!(svc.list_active(&uid, 10).await.unwrap().len(), 2);

    // Create branch, checkout
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Purge by topic on branch
    memoria_mcp::tools::call(
        "memory_purge",
        json!({"topic": "database config"}),
        &svc,
        &uid,
    )
    .await
    .expect("purge by topic on branch");

    // Branch should have only cache config
    let branch_mems = svc.list_active(&uid, 10).await.unwrap();
    assert!(
        !branch_mems.iter().any(|m| m.content.contains("database")),
        "database config should be purged on branch"
    );

    // Switch to main — both should still be there
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(
        main_mems.len(),
        2,
        "main should still have both memories, got: {:?}",
        main_mems.iter().map(|m| &m.content).collect::<Vec<_>>()
    );
    println!("✅ purge_by_topic on branch isolated from main");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 25. purge_batch on branch does NOT affect main ───────────────────────────

#[tokio::test]
async fn test_purge_batch_on_branch_isolated_from_main() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("batchiso");

    // Store two memories on main
    store_mem("batch keep alpha", &svc, &uid).await;
    store_mem("batch keep beta", &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(main_mems.len(), 2);
    let ids: Vec<String> = main_mems.iter().map(|m| m.memory_id.clone()).collect();

    // Create branch, checkout
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;

    // Purge batch on branch (comma-separated IDs)
    let batch = format!("{},{}", ids[0], ids[1]);
    memoria_mcp::tools::call("memory_purge", json!({"memory_id": batch}), &svc, &uid)
        .await
        .expect("purge batch on branch");

    // Branch should be empty
    let branch_mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(
        branch_mems.len(),
        0,
        "branch should have 0 memories after batch purge"
    );

    // Switch to main — both should still be there
    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    let main_mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(
        main_mems.len(),
        2,
        "main should still have both memories, got: {:?}",
        main_mems.iter().map(|m| &m.content).collect::<Vec<_>>()
    );
    println!("✅ purge_batch on branch isolated from main");

    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 26. correct with sensitive content is blocked ────────────────────────────

#[tokio::test]
async fn test_correct_blocks_sensitive_content() {
    let (svc, _git, uid, _ctx) = setup().await;

    // Store a normal memory
    store_mem("database config info", &svc, &uid).await;
    let mems = svc.list_active(&uid, 10).await.unwrap();
    let mid = mems[0].memory_id.clone();

    // Try to correct with sensitive content (password pattern → HIGH tier → blocked)
    let result = memoria_mcp::tools::call(
        "memory_correct",
        json!({"memory_id": mid, "new_content": "password=supersecret123"}),
        &svc,
        &uid,
    )
    .await;

    // Should fail with Blocked error
    assert!(
        result.is_err(),
        "correct with sensitive content should be blocked"
    );
    let err = result.unwrap_err().to_string();
    assert!(
        err.contains("sensitive") || err.contains("Blocked"),
        "error should mention sensitive/blocked, got: {err}"
    );

    // Original memory should be untouched
    let mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(mems.len(), 1);
    assert_eq!(mems[0].content, "database config info");
    println!("✅ correct blocks sensitive content");
}

// ── 27. correct triggers entity extraction ───────────────────────────────────

#[tokio::test]
async fn test_correct_triggers_entity_extraction() {
    let (svc, _git, uid, _ctx) = setup().await;

    // Store a memory with an entity
    store_mem("Project uses PostgreSQL database", &svc, &uid).await;
    // Wait for async entity extraction from store
    tokio::time::sleep(tokio::time::Duration::from_secs(2)).await;

    let mems = svc.list_active(&uid, 10).await.unwrap();
    let mid = mems[0].memory_id.clone();

    // Correct it to mention a different entity
    let r = memoria_mcp::tools::call(
        "memory_correct",
        json!({"memory_id": mid, "new_content": "Project uses MatrixOne and Redis"}),
        &svc,
        &uid,
    )
    .await
    .expect("correct");
    let t = text(&r);
    assert!(t.contains("MatrixOne"), "corrected content: {t}");

    let new_mid = t
        .split_whitespace()
        .nth(2)
        .unwrap_or("")
        .trim_end_matches(':');

    // Wait for async entity extraction worker to process the corrected memory.
    // The worker writes to mem_memory_entity_links (graph table).
    let sql = svc.sql_store.as_ref().expect("sql_store");
    let graph = sql.graph_store();
    let mut found = false;
    for _ in 0..10 {
        tokio::time::sleep(tokio::time::Duration::from_millis(500)).await;
        let unlinked = graph
            .get_unlinked_memories(&uid, 100)
            .await
            .unwrap_or_default();
        // If new_mid is NOT in unlinked, it means entity links were created
        if !unlinked.iter().any(|(m, _)| m == new_mid) {
            found = true;
            break;
        }
    }
    assert!(
        found,
        "corrected memory {new_mid} should have entity links within 5s"
    );
    println!("✅ correct triggers entity extraction: new memory {new_mid} is entity-linked");
}

// ── 28. REST API get/correct/delete work on branch-only memories ─────────────
// This tests that the permission check uses get_for_user (branch-aware)
// rather than get (main-only).

#[tokio::test]
async fn test_get_for_user_finds_branch_only_memory() {
    let (svc, git, uid, _ctx) = setup().await;
    let branch = bname("getuser");

    // Create branch, checkout, store a branch-only memory
    gc("memory_branch", json!({"name": branch}), &git, &svc, &uid).await;
    gc("memory_checkout", json!({"name": branch}), &git, &svc, &uid).await;
    store_mem("branch-only secret", &svc, &uid).await;

    let branch_mems = svc.list_active(&uid, 10).await.unwrap();
    let branch_mid = branch_mems
        .iter()
        .find(|m| m.content == "branch-only secret")
        .expect("branch memory should exist")
        .memory_id
        .clone();

    // get_for_user should find it (branch-aware)
    let found = svc.get_for_user(&uid, &branch_mid).await.unwrap();
    assert!(
        found.is_some(),
        "get_for_user should find branch-only memory"
    );
    assert_eq!(found.unwrap().content, "branch-only secret");

    // plain get() should NOT find it (hardcoded to mem_memories)
    let plain_get = svc.get(&branch_mid).await;
    assert!(
        plain_get.is_err() || plain_get.unwrap().is_none(),
        "plain get() should not resolve branch-only memory in multi-db"
    );

    println!("✅ get_for_user finds branch-only memory, get() does not");

    gc("memory_checkout", json!({"name": "main"}), &git, &svc, &uid).await;
    gc(
        "memory_branch_delete",
        json!({"name": branch}),
        &git,
        &svc,
        &uid,
    )
    .await;
}

// ── 29. Micro-batch entity extraction: burst writes are batched correctly ────

#[tokio::test]
async fn test_micro_batch_entity_extraction() {
    let (svc, _git, uid, _ctx) = setup().await;

    // Burst-write 10 memories with distinct entities — should trigger micro-batching
    let contents = [
        "Using Rust for backend",
        "PostgreSQL is the database",
        "Redis for caching",
        "Docker for containers",
        "Kubernetes orchestration",
        "GitHub for version control",
        "Python for scripts",
        "TypeScript frontend",
        "MatrixOne analytics",
        "Tokio async runtime",
    ];
    for content in &contents {
        store_mem(content, &svc, &uid).await;
    }

    // Wait for async entity extraction (micro-batch should process all)
    tokio::time::sleep(tokio::time::Duration::from_secs(3)).await;

    // Verify all memories have entity links
    let sql = svc.sql_store.as_ref().expect("sql_store");
    let graph = sql.graph_store();
    let unlinked = graph
        .get_unlinked_memories(&uid, 100)
        .await
        .unwrap_or_default();

    // All 10 memories should have at least one entity extracted
    let mems = svc.list_active(&uid, 20).await.unwrap();
    assert_eq!(mems.len(), 10, "should have 10 memories");

    let linked_count = mems
        .iter()
        .filter(|m| !unlinked.iter().any(|(mid, _)| mid == &m.memory_id))
        .count();
    assert!(
        linked_count >= 8,
        "at least 8/10 memories should have entity links (got {linked_count})"
    );
    println!("✅ micro-batch entity extraction: {linked_count}/10 memories linked");
}

// ── 30. Batch upsert entities with duplicates across jobs ────────────────────

#[tokio::test]
async fn test_batch_entity_deduplication_across_memories() {
    let (svc, _git, uid, ctx) = setup().await;

    // Multiple memories mention the same entity — should deduplicate in batch
    store_mem("Rust is great for systems programming", &svc, &uid).await;
    store_mem("I love Rust for its safety", &svc, &uid).await;
    store_mem("Rust and Go are both compiled", &svc, &uid).await;

    tokio::time::sleep(tokio::time::Duration::from_secs(2)).await;

    // Check that "rust" entity exists only once
    let sql = ctx.user_store(&uid).await;
    let graph = sql.graph_store();
    let entities = graph.get_user_entities(&uid).await.unwrap();

    let rust_count = entities.iter().filter(|(name, _)| name == "rust").count();
    assert_eq!(rust_count, 1, "rust entity should exist exactly once");

    // All 3 memories should link to the same rust entity
    let mems = svc.list_active(&uid, 10).await.unwrap();
    assert_eq!(mems.len(), 3);

    // Verify links exist (not unlinked)
    let unlinked = graph
        .get_unlinked_memories(&uid, 100)
        .await
        .unwrap_or_default();
    let linked = mems
        .iter()
        .filter(|m| !unlinked.iter().any(|(mid, _)| mid == &m.memory_id))
        .count();
    assert!(
        linked >= 2,
        "at least 2/3 memories should be linked to rust entity"
    );
    println!(
        "✅ batch entity deduplication: rust entity created once, linked to multiple memories"
    );
}
