//! Regression test for REST correction endpoints accepting blank new_content.
//!
//! Run (requires DATABASE_URL):
//!   cargo test -p memoria-api --test correct_blank_content -- --nocapture
mod support;

use serde_json::{json, Value};

async fn spawn_server() -> (String, reqwest::Client, support::multi_db::ApiTestServer) {
    let server = support::multi_db::spawn_api_server(
        "correct_blank_content",
        std::env::var("EMBEDDING_DIM")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(1024),
        String::new(),
        None,
        None,
        None,
        false,
    )
    .await;
    (server.base.clone(), server.client.clone(), server)
}

async fn active_contents(client: &reqwest::Client, base: &str, uid: &str) -> Vec<String> {
    let body: Value = client
        .get(format!("{base}/v1/memories?limit=50"))
        .header("X-User-Id", uid)
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    body["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|m| m["content"].as_str().unwrap().to_string())
        .collect()
}

#[tokio::test]
async fn correct_rejects_blank_new_content_without_changing_memory() {
    let (base, client, _server) = spawn_server().await;
    let uid = format!("correct_blank_{}", uuid::Uuid::new_v4().simple());

    // A missing target must not mask a blank correction with a 404.
    let missing_id = uuid::Uuid::new_v4().simple();
    for request in [
        client
            .put(format!("{base}/v1/memories/{missing_id}/correct"))
            .json(&json!({"new_content": " "})),
        client
            .post(format!("{base}/v1/memories/correct"))
            .json(&json!({"query": "tea", "new_content": " "})),
    ] {
        let response = request.header("X-User-Id", &uid).send().await.unwrap();
        assert_eq!(response.status(), 422);
        assert_eq!(
            response.text().await.unwrap(),
            "new_content must not be empty"
        );
    }

    let stored: Value = client
        .post(format!("{base}/v1/memories"))
        .header("X-User-Id", &uid)
        .json(&json!({"content": "blank correction target about tea"}))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let mid = stored["memory_id"].as_str().unwrap().to_string();

    for blank in ["", "   ", "\t\n"] {
        let r = client
            .put(format!("{base}/v1/memories/{mid}/correct"))
            .header("X-User-Id", &uid)
            .json(&json!({"new_content": blank}))
            .send()
            .await
            .unwrap();
        let status = r.status();
        let body = r.text().await.unwrap();
        assert_eq!(
            status, 422,
            "PUT correct with new_content {blank:?} must be rejected: {body}"
        );

        let r = client
            .post(format!("{base}/v1/memories/correct"))
            .header("X-User-Id", &uid)
            .json(&json!({"query": "tea", "new_content": blank}))
            .send()
            .await
            .unwrap();
        let status = r.status();
        let body = r.text().await.unwrap();
        assert_eq!(
            status, 422,
            "POST correct with new_content {blank:?} must be rejected: {body}"
        );
    }

    assert_eq!(
        active_contents(&client, &base, &uid).await,
        vec!["blank correction target about tea".to_string()],
        "rejected corrections must not change stored memories"
    );

    let r = client
        .put(format!("{base}/v1/memories/{mid}/correct"))
        .header("X-User-Id", &uid)
        .json(&json!({"new_content": "corrected content"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200, "non-blank correction must keep working");
}
