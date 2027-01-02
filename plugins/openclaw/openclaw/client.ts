import type {
  MemoriaMemoryType,
  MemoriaPluginConfig,
  MemoriaTrustTier,
} from "./config.js";
import { MEMORIA_MEMORY_TYPES } from "./config.js";
import { MemoriaHttpTransport } from "./http-client.js";

export type MemoriaMemoryRecord = {
  memory_id: string;
  content: string;
  memory_type?: string;
  trust_tier?: string | null;
  confidence?: number | null;
  initial_confidence?: number;
  retrieval_score?: number | null;
  session_id?: string | null;
  is_active?: boolean;
  observed_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
};

export type MemoriaProfileResponse = {
  user_id: string;
  profile: string | null;
  stats?: Record<string, unknown>;
};

export type MemoriaBranchRecord = {
  name: string;
  branch_db?: string;
  active?: boolean;
};

export type MemoriaSnapshotSummary = {
  name: string;
  snapshot_name: string;
  description?: string | null;
  timestamp: string;
};

export type MemoriaListMemoriesResponse = {
  items: MemoriaMemoryRecord[];
  count: number;
  user_id: string;
  backend: string;
  partial?: boolean;
  include_inactive?: boolean;
  limitations?: string[];
};

export type MemoriaStatsResponse = {
  backend: string;
  user_id: string;
  activeMemoryCount: number;
  inactiveMemoryCount: number | null;
  byType: Record<string, number>;
  entityCount: number | null;
  snapshotCount: number | null;
  branchCount: number | null;
  healthWarnings: string[];
  partial?: boolean;
  limitations?: string[];
};

type McpContentBlock = {
  type?: string;
  text?: string;
};

const MEMORY_LINE_RE = /^\[([^\]]+)\] \(([^)]+)\) ?([\s\S]*)$/;

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function tryParseJson(raw: string): unknown {
  try {
    return JSON.parse(raw);
  } catch {
    return undefined;
  }
}

function normalizeMemoryRecord(value: Record<string, unknown>) {
  return {
    memory_id: typeof value.memory_id === "string" ? value.memory_id : "",
    content: typeof value.content === "string" ? value.content : "",
    memory_type:
      typeof value.memory_type === "string"
        ? value.memory_type
        : typeof value.type === "string"
          ? value.type
          : undefined,
    trust_tier:
      typeof value.trust_tier === "string" || value.trust_tier === null
        ? (value.trust_tier as string | null)
        : undefined,
    confidence:
      typeof value.confidence === "number" && Number.isFinite(value.confidence)
        ? value.confidence
        : null,
    // Initial confidence is a memory property, not a retrieval relevance score.
    initial_confidence:
      typeof value.initial_confidence === "number" && Number.isFinite(value.initial_confidence)
        ? value.initial_confidence
        : undefined,
    retrieval_score:
      typeof value.retrieval_score === "number" && Number.isFinite(value.retrieval_score)
        ? value.retrieval_score
        : null,
    session_id:
      typeof value.session_id === "string" || value.session_id === null
        ? (value.session_id as string | null)
        : undefined,
    is_active: typeof value.is_active === "boolean" ? value.is_active : true,
    observed_at:
      typeof value.observed_at === "string" || value.observed_at === null
        ? (value.observed_at as string | null)
        : undefined,
    created_at:
      typeof value.created_at === "string" || value.created_at === null
        ? (value.created_at as string | null)
        : undefined,
    updated_at:
      typeof value.updated_at === "string" || value.updated_at === null
        ? (value.updated_at as string | null)
        : undefined,
  };
}

function normalizeTypeCounts(value: unknown): Record<string, number> {
  const counts = Object.fromEntries(MEMORIA_MEMORY_TYPES.map((type) => [type, 0])) as Record<
    string,
    number
  >;
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return counts;
  }
  for (const [key, raw] of Object.entries(value)) {
    if (typeof raw === "number" && Number.isFinite(raw)) {
      counts[key] = raw;
    }
  }
  return counts;
}

function extractToolText(result: unknown): string {
  const record = asRecord(result);
  if (!record) {
    return typeof result === "string" ? result : "";
  }

  const content = record.content;
  if (!Array.isArray(content)) {
    return typeof record.text === "string" ? record.text : "";
  }

  const parts: string[] = [];
  for (const entry of content) {
    const block = entry as McpContentBlock;
    if (block?.type === "text" && typeof block.text === "string") {
      parts.push(block.text);
    }
  }
  return parts.join("\n");
}

function parseMemoryTextList(text: string): MemoriaMemoryRecord[] {
  const trimmed = text.trim();
  if (!trimmed || trimmed.startsWith("No relevant memories found.") || trimmed === "No memories found.") {
    return [];
  }

  const structured = tryParseJson(trimmed);
  const structuredRecord = asRecord(structured);
  const structuredItems = Array.isArray(structured)
    ? structured
    : Array.isArray(structuredRecord?.results)
      ? structuredRecord.results
      : Array.isArray(structuredRecord?.items)
        ? structuredRecord.items
        : null;
  if (structuredItems) {
    return structuredItems
      .map((entry) => asRecord(entry))
      .filter((entry): entry is Record<string, unknown> => Boolean(entry))
      .map((entry) => normalizeMemoryRecord(entry));
  }

  const memories: MemoriaMemoryRecord[] = [];
  let current: MemoriaMemoryRecord | null = null;

  for (const line of trimmed.split(/\r?\n/)) {
    const match = line.match(MEMORY_LINE_RE);
    if (match) {
      if (current) {
        memories.push(normalizeMemoryRecord(current));
      }
      current = {
        memory_id: match[1].trim(),
        memory_type: match[2].trim(),
        content: match[3] ?? "",
      };
      continue;
    }

    if (current) {
      current.content = current.content ? `${current.content}\n${line}` : line;
    }
  }

  if (current) {
    memories.push(normalizeMemoryRecord(current));
  }

  return memories;
}

/** Reads the transport's `has_more` flag; undefined when the payload does not carry one. */
function parseListHasMore(text: string): boolean | undefined {
  const record = asRecord(tryParseJson(text.trim()));
  return typeof record?.has_more === "boolean" ? record.has_more : undefined;
}

function parsePurgedCount(text: string): number {
  const match = text.match(/Purged (\d+) memory/);
  return match ? Number.parseInt(match[1], 10) : 0;
}

function parseSnapshotList(text: string): MemoriaSnapshotSummary[] {
  const lines = text.trim().split(/\r?\n/);
  if (lines.length === 0 || !lines[0].startsWith("Snapshots (")) {
    return [];
  }

  const snapshots: MemoriaSnapshotSummary[] = [];
  for (const line of lines.slice(1)) {
    const trimmed = line.trim();
    if (!trimmed) {
      continue;
    }
    const splitIndex = trimmed.lastIndexOf(" (");
    if (splitIndex <= 0 || !trimmed.endsWith(")")) {
      continue;
    }
    const name = trimmed.slice(0, splitIndex);
    const timestamp = trimmed.slice(splitIndex + 2, -1);
    snapshots.push({
      name,
      snapshot_name: name,
      timestamp,
    });
  }
  return snapshots;
}

function parseSnapshotCreated(text: string, name: string): MemoriaSnapshotSummary {
  const match = text.match(/^Snapshot '(.+)' created at(?: (.+))?$/s);
  return {
    name: match?.[1] ?? name,
    snapshot_name: match?.[1] ?? name,
    timestamp: match?.[2] ?? "",
  };
}

function parseBranches(text: string): MemoriaBranchRecord[] {
  const lines = text.trim().split(/\r?\n/);
  if (lines.length === 0 || lines[0] !== "Branches:") {
    return [];
  }

  const branches: MemoriaBranchRecord[] = [];
  let explicitActive = false;

  for (const line of lines.slice(1)) {
    const trimmed = line.trim();
    if (!trimmed) {
      continue;
    }
    const active = trimmed.endsWith(" ← active");
    const name = active ? trimmed.slice(0, -" ← active".length).trim() : trimmed;
    explicitActive ||= active;
    branches.push({ name, active });
  }

  if (!explicitActive) {
    const main = branches.find((branch) => branch.name === "main");
    if (main) {
      main.active = true;
    }
  }

  return branches;
}

function parseJsonText(text: string): Record<string, unknown> | null {
  const parsed = tryParseJson(text);
  return asRecord(parsed);
}

function parseGenericResult(text: string): Record<string, unknown> {
  return parseJsonText(text) ?? { message: text };
}

export class MemoriaClient {
  private readonly sessions = new Map<string, MemoriaHttpTransport>();
  private readonly memoryCache = new Map<string, MemoriaMemoryRecord>();
  /**
   * Bumped whenever a user's cache is invalidated. A read captures the current
   * value before issuing its request and only caches its response if the value
   * is unchanged — otherwise a request that was already in flight during an
   * invalidation would write pre-purge (or pre-checkout) records back in.
   */
  private readonly cacheGeneration = new Map<string, number>();
  private governanceGeneration = 0;

  constructor(private readonly config: MemoriaPluginConfig) {}

  close() {
    for (const session of this.sessions.values()) {
      session.close();
    }
    this.sessions.clear();
  }

  async health(userId: string) {
    const transport = this.getSession(userId);
    const result = await transport.healthCheck();
    return {
      status: result.status,
      mode: this.config.backend,
      instance_id: result.instance_id,
      db: result.db,
      warnings: [],
    };
  }

  async storeMemory(params: {
    userId: string;
    content: string;
    memoryType: MemoriaMemoryType;
    trustTier?: MemoriaTrustTier;
    sessionId?: string;
    source?: string;
  }) {
    const generation = this.currentGeneration(params.userId);
    const receipt = await this.getSession(params.userId).mutateMemory("memory_store", {
      content: params.content,
      memory_type: params.memoryType,
      session_id: params.sessionId,
      trust_tier: params.trustTier,
    });
    const record = normalizeMemoryRecord({
      memory_type: params.memoryType,
      trust_tier: params.trustTier ?? null,
      session_id: params.sessionId ?? null,
      ...receipt,
    });
    this.cacheAfterDedup(params.userId, [record], generation);
    return record;
  }

  async retrieve(params: {
    userId: string;
    query: string;
    topK: number;
    memoryTypes?: MemoriaMemoryType[];
    sessionId?: string;
    includeCrossSession?: boolean;
  }) {
    const generation = this.currentGeneration(params.userId);
    const text = await this.callToolText(params.userId, "memory_retrieve", {
      query: params.query,
      top_k: params.topK,
      memory_types: params.memoryTypes,
      session_id: params.sessionId,
    });
    const memories = parseMemoryTextList(text);
    this.cacheMemories(params.userId, memories, generation);
    return memories;
  }

  async search(params: {
    userId: string;
    query: string;
    topK: number;
    requireComplete?: boolean;
  }) {
    const generation = this.currentGeneration(params.userId);
    const text = await this.callToolText(params.userId, "memory_search", {
      query: params.query,
      top_k: params.topK,
      require_complete: params.requireComplete,
    });
    const memories = parseMemoryTextList(text);
    this.cacheMemories(params.userId, memories, generation);
    return memories;
  }

  async getMemory(params: {
    userId: string;
    memoryId: string;
  }) {
    const cached = this.memoryCache.get(this.memoryCacheKey(params.userId, params.memoryId));
    if (cached) {
      return cached;
    }

    const generation = this.currentGeneration(params.userId);
    const text = await this.callToolText(params.userId, "memory_get", {
      memory_id: params.memoryId,
    });
    const record = asRecord(tryParseJson(text));
    // Reject payloads that are not the requested memory (e.g. an empty-body
    // `{ ok: true }`) so they are never cached under a bogus ID.
    if (!record || record.memory_id !== params.memoryId) {
      return null;
    }
    const memory = normalizeMemoryRecord(record);
    this.cacheMemories(params.userId, [memory], generation);
    return memory;
  }

  async listMemories(params: {
    userId: string;
    memoryType?: MemoriaMemoryType;
    limit: number;
    sessionId?: string;
    includeInactive?: boolean;
  }): Promise<MemoriaListMemoriesResponse> {
    const needsClientFiltering = Boolean(params.memoryType) && this.config.backend !== "api";
    const scanLimit = needsClientFiltering
      ? Math.min(2000, Math.max(params.limit, params.limit * this.config.maxListPages))
      : params.limit;

    const generation = this.currentGeneration(params.userId);
    const text = await this.callToolText(params.userId, "memory_list", {
      limit: scanLimit,
      session_id: params.sessionId,
      ...(this.config.backend === "api" && params.memoryType ? { memory_type: params.memoryType } : {}),
    });
    let items = parseMemoryTextList(text);
    const hasMore = parseListHasMore(text) ?? items.length >= scanLimit;
    this.cacheMemories(params.userId, items, generation);

    const limitations: string[] = [];
    if (params.memoryType) {
      items = items.filter((memory) => memory.memory_type === params.memoryType);
      if (needsClientFiltering) {
        limitations.push("memoryType filtering is applied client-side from a bounded Rust MCP scan.");
      }
    }
    if (params.includeInactive) {
      limitations.push("Rust Memoria MCP only lists active memories.");
    }

    const partial = limitations.length > 0 || hasMore;

    return {
      items: items.slice(0, params.limit),
      count: Math.min(items.length, params.limit),
      user_id: params.userId,
      backend: this.config.backend,
      partial,
      include_inactive: params.includeInactive ?? false,
      ...(limitations.length > 0 ? { limitations } : {}),
    };
  }

  async stats(userId: string): Promise<MemoriaStatsResponse> {
    const scanLimit = Math.min(2000, Math.max(200, this.config.maxListPages * 50));
    const list = await this.listMemories({ userId, limit: scanLimit });
    const byType = normalizeTypeCounts(undefined);
    for (const item of list.items) {
      const type = item.memory_type ?? "semantic";
      byType[type] = (byType[type] ?? 0) + 1;
    }

    const limitations = [
      ...(list.limitations ?? []),
      // getSession uses HTTP even when the configured backend is embedded.
      "Statistics are derived from REST API memory lists. Inactive-memory and entity totals are unavailable.",
    ];
    if (list.partial) {
      limitations.push(
        "Active-memory and per-type counts are based on an incomplete memory scan and may be lower than actual totals.",
      );
    }

    let snapshotCount: number | null = null;
    try {
      snapshotCount = (await this.listSnapshots(userId)).length;
    } catch (error) {
      limitations.push(
        `Snapshot statistics unavailable: ${error instanceof Error ? error.message : String(error)}`,
      );
    }

    let branchCount: number | null = null;
    try {
      branchCount = (await this.branchList(userId)).length;
    } catch (error) {
      limitations.push(
        `Branch statistics unavailable: ${error instanceof Error ? error.message : String(error)}`,
      );
    }

    return {
      backend: this.config.backend,
      user_id: userId,
      activeMemoryCount: list.items.length,
      inactiveMemoryCount: null,
      byType,
      entityCount: null,
      snapshotCount,
      branchCount,
      healthWarnings: [],
      partial: true,
      limitations,
    };
  }

  async correctById(params: {
    userId: string;
    memoryId: string;
    newContent: string;
    reason?: string;
  }) {
    const generation = this.currentGeneration(params.userId);
    const receipt = await this.getSession(params.userId).mutateMemory("memory_correct", {
      memory_id: params.memoryId,
      new_content: params.newContent,
      reason: params.reason ?? "",
    });
    const corrected = normalizeMemoryRecord(receipt);
    // Assessed before this method's own bump below. A generation change does not
    // mean the cache is empty — invalidateMemoryIds keeps unrelated ids — so it
    // gates only whether the replacement can be cached, never the invalidation.
    const unchanged = generation === this.currentGeneration(params.userId);
    // The original was superseded no matter what else happened meanwhile, so it
    // must stop serving its old content unconditionally.
    this.invalidateMemoryIds(params.userId, [params.memoryId]);
    if (unchanged) {
      this.cacheMemories(params.userId, [corrected], this.currentGeneration(params.userId));
    }
    return corrected;
  }

  async correctByQuery(params: {
    userId: string;
    query: string;
    newContent: string;
    reason?: string;
  }) {
    const generation = this.currentGeneration(params.userId);
    const receipt = await this.getSession(params.userId).mutateMemory("memory_correct", {
      query: params.query,
      new_content: params.newContent,
      reason: params.reason ?? "",
    });
    const corrected = normalizeMemoryRecord(receipt);
    // Checked before the invalidation below, which would otherwise make this
    // method's own bump look like an intervening one. As in correctById, it
    // gates caching only — a correction always invalidates.
    const unchanged = generation === this.currentGeneration(params.userId);
    // Which memory was superseded is not knowable from the response, so no
    // cached record for this user can be trusted any more.
    this.invalidateUserCache(params.userId);
    if (unchanged) {
      this.cacheMemories(params.userId, [corrected], this.currentGeneration(params.userId));
    }
    return corrected;
  }

  async deleteMemory(params: {
    userId: string;
    memoryId: string;
    reason?: string;
  }) {
    const text = await this.callToolText(params.userId, "memory_purge", {
      memory_id: params.memoryId,
      reason: params.reason ?? "",
    });
    this.invalidateMemoryIds(
      params.userId,
      params.memoryId.split(",").map((entry) => entry.trim()),
    );
    return { purged: parsePurgedCount(text) };
  }

  async purgeMemory(params: {
    userId: string;
    memoryId?: string;
    topic?: string;
    reason?: string;
  }) {
    const text = await this.callToolText(params.userId, "memory_purge", {
      memory_id: params.memoryId,
      topic: params.topic,
      reason: params.reason ?? "",
    });
    if (params.memoryId) {
      this.invalidateMemoryIds(
        params.userId,
        params.memoryId.split(",").map((entry) => entry.trim()),
      );
    } else {
      // A topic purge does not report which ids it removed, so no cached record
      // for this user can be trusted. Deliberately not gated on the purged count:
      // that comes from a regex over human-readable text and reads 0 for a JSON
      // body, and over-invalidating only costs a cache miss. A failed call throws
      // above, so the cache survives failures.
      this.invalidateUserCache(params.userId);
    }
    return { purged: parsePurgedCount(text), message: text };
  }

  async profile(userId: string): Promise<MemoriaProfileResponse> {
    // The text tool's empty-profile message can itself be valid profile content.
    const profile = await this.getSession(userId).getProfile();
    return {
      user_id: userId,
      profile,
    };
  }

  async governance(params: {
    userId: string;
    force?: boolean;
  }) {
    let result: Record<string, unknown> | undefined;
    try {
      result = parseGenericResult(
        await this.callToolText(params.userId, "memory_governance", {
          force: params.force ?? false,
        }),
      );
      return result;
    } finally {
      // Quarantine deletes rows before later cleanup steps can fail. Only a
      // cooldown skip guarantees that the cached records are still untouched.
      if (result?.skipped !== true) {
        // The API key scopes governance across all local userId aliases.
        this.memoryCache.clear();
        this.governanceGeneration++;
      }
    }
  }

  async consolidate(params: {
    userId: string;
    force?: boolean;
  }) {
    return parseGenericResult(
      await this.callToolText(params.userId, "memory_consolidate", {
        force: params.force ?? false,
      }),
    );
  }

  async reflect(params: {
    userId: string;
    force?: boolean;
    mode?: string;
  }) {
    return parseGenericResult(
      await this.callToolText(params.userId, "memory_reflect", {
        force: params.force ?? false,
        mode: params.mode ?? "auto",
      }),
    );
  }

  async extractEntities(params: {
    userId: string;
    force?: boolean;
    mode?: string;
  }) {
    return parseGenericResult(
      await this.callToolText(params.userId, "memory_extract_entities", {
        force: params.force ?? false,
        mode: params.mode ?? "auto",
      }),
    );
  }

  async linkEntities(params: {
    userId: string;
    entities: Array<Record<string, unknown>>;
  }) {
    return parseGenericResult(
      await this.callToolText(params.userId, "memory_link_entities", {
        entities: JSON.stringify(params.entities),
      }),
    );
  }

  async rebuildIndex(table: string) {
    return { message: "rebuild_index is managed by the cloud service and not available via API." };
  }

  async observe(params: {
    userId: string;
    messages: Array<{ role: string; content: string }>;
    sourceEventIds?: string[];
    sessionId?: string;
  }) {
    const generation = this.currentGeneration(params.userId);
    const text = await this.callToolText(params.userId, "memory_observe", {
      messages: params.messages,
      session_id: params.sessionId,
    });
    const payload = parseJsonText(text);
    const memories = Array.isArray(payload?.memories)
      ? payload.memories
          .map((entry) => asRecord(entry))
          .filter((entry): entry is Record<string, unknown> => Boolean(entry))
          .map((entry) => normalizeMemoryRecord(entry))
      : [];
    this.cacheAfterDedup(params.userId, memories, generation);
    return memories;
  }

  private cacheAfterDedup(userId: string, records: MemoriaMemoryRecord[], generation: number) {
    if (records.length === 0) return;
    const unchanged = generation === this.currentGeneration(userId);
    // Store and observe can supersede an ID absent from the receipt. All
    // sessions on this client use the same API key, including pending reads.
    this.memoryCache.clear();
    for (const id of this.sessions.keys()) {
      this.bumpGeneration(id);
    }
    // An observation can itself supersede an earlier candidate in the batch.
    if (unchanged && records.length === 1) {
      this.cacheMemories(userId, records, this.currentGeneration(userId));
    }
  }

  async createSnapshot(params: {
    userId: string;
    name: string;
    description?: string;
  }) {
    const text = await this.callToolText(params.userId, "memory_snapshot", {
      name: params.name,
      description: params.description ?? "",
    });
    return parseSnapshotCreated(text, params.name);
  }

  async listSnapshots(userId: string) {
    const text = await this.callToolText(userId, "memory_snapshots", {});
    return parseSnapshotList(text);
  }

  async rollbackSnapshot(params: {
    userId: string;
    name: string;
  }) {
    const result = parseGenericResult(
      await this.callToolText(params.userId, "memory_rollback", {
        name: params.name,
      }),
    );
    // Rolling back replaces the visible memory state wholesale.
    this.invalidateUserCache(params.userId);
    return result;
  }

  async branchCreate(params: {
    userId: string;
    name: string;
    fromSnapshot?: string;
    fromTimestamp?: string;
  }) {
    return parseGenericResult(
      await this.callToolText(params.userId, "memory_branch", {
        name: params.name,
        from_snapshot: params.fromSnapshot,
        from_timestamp: params.fromTimestamp,
      }),
    );
  }

  async branchList(userId: string) {
    const result = await this.getSession(userId).callTool("memory_branches", {});
    const structured = asRecord(asRecord(result)?.structuredContent);
    const branches = structured?.branches ?? structured?.items;
    if (Array.isArray(branches)) {
      return branches.flatMap((entry): MemoriaBranchRecord[] => {
        const branch = asRecord(entry);
        return branch && typeof branch.name === "string"
          ? [{ name: branch.name, active: branch.active === true }]
          : [];
      });
    }
    // Older responses may only carry the published text representation.
    const text = extractToolText(result).trim();
    if (!text) {
      throw new Error("Memoria tool 'memory_branches' returned no text content.");
    }
    return parseBranches(text);
  }

  async branchCheckout(params: {
    userId: string;
    name: string;
  }) {
    const result = parseGenericResult(
      await this.callToolText(params.userId, "memory_checkout", {
        name: params.name,
      }),
    );
    // The cache key carries no branch, so the same id can mean different
    // content after a checkout.
    this.invalidateUserCache(params.userId);
    return result;
  }

  async branchDelete(params: {
    userId: string;
    name: string;
  }) {
    const result = parseGenericResult(
      await this.callToolText(params.userId, "memory_branch_delete", {
        name: params.name,
      }),
    );
    // Deleting the active branch resets the backend to main, so this has the
    // same cache implications as a checkout. The response does not say whether
    // the deleted branch was the active one, so invalidate either way.
    this.invalidateUserCache(params.userId);
    return result;
  }

  async branchMerge(params: {
    userId: string;
    source: string;
    strategy: string;
  }) {
    const result = parseGenericResult(
      await this.callToolText(params.userId, "memory_merge", {
        source: params.source,
        strategy: params.strategy,
      }),
    );
    // A merge can supersede or add records on the active branch.
    this.invalidateUserCache(params.userId);
    return result;
  }

  async branchDiff(params: {
    userId: string;
    source: string;
    limit: number;
  }) {
    return parseGenericResult(
      await this.callToolText(params.userId, "memory_diff", {
        source: params.source,
        limit: params.limit,
      }),
    );
  }

  /**
   * Drop every cached record for one user, leaving other users untouched.
   * Used after operations whose effect on individual memories cannot be known
   * from the response (a topic purge, a correction found by query) or that
   * change which memories are visible at all (branch checkout/merge, snapshot
   * rollback — the cache key carries no branch or version).
   */
  private invalidateUserCache(userId: string) {
    const prefix = `${userId}::`;
    for (const key of this.memoryCache.keys()) {
      if (key.startsWith(prefix)) {
        this.memoryCache.delete(key);
      }
    }
    this.bumpGeneration(userId);
  }

  /**
   * Drop specific ids and still advance the generation: a read dispatched
   * before the mutation holds the old generation and would otherwise restore
   * exactly the superseded or deleted record. Unrelated cached ids survive.
   */
  private invalidateMemoryIds(userId: string, memoryIds: string[]) {
    for (const memoryId of memoryIds) {
      if (memoryId) {
        this.memoryCache.delete(this.memoryCacheKey(userId, memoryId));
      }
    }
    this.bumpGeneration(userId);
  }

  private bumpGeneration(userId: string) {
    this.cacheGeneration.set(userId, (this.cacheGeneration.get(userId) ?? 0) + 1);
  }

  private currentGeneration(userId: string) {
    return this.governanceGeneration + (this.cacheGeneration.get(userId) ?? 0);
  }

  private cacheMemories(userId: string, memories: MemoriaMemoryRecord[], generation?: number) {
    // A response that was already in flight when the cache was invalidated
    // describes a state the backend has since left behind.
    if (generation !== undefined && generation !== this.currentGeneration(userId)) {
      return;
    }
    for (const memory of memories) {
      if (!memory.memory_id) {
        continue;
      }
      this.memoryCache.set(this.memoryCacheKey(userId, memory.memory_id), memory);
    }
  }

  private memoryCacheKey(userId: string, memoryId: string) {
    return `${userId}::${memoryId}`;
  }

  private async callToolText(
    userId: string,
    name: string,
    args: Record<string, unknown>,
  ): Promise<string> {
    const session = this.getSession(userId);
    const result = await session.callTool(name, args);
    const text = extractToolText(result).trim();
    if (text) {
      return text;
    }
    throw new Error(`Memoria tool '${name}' returned no text content.`);
  }

  private getSession(userId: string): MemoriaHttpTransport {
    const key = userId;
    const existing = this.sessions.get(key);
    if (existing?.isAlive()) {
      return existing;
    }
    existing?.close();
    const created = new MemoriaHttpTransport(this.config, userId);
    this.sessions.set(key, created);
    return created;
  }
}
