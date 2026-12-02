# RAG Agent: Wafer Preparation Process Control (`prepare_wafer`) with Episodic Vector Memory

![Grounding and Extending Agent Memory with RAG](ozkary-grounding-and-extending-agent-memory-with-rag.jpg)


`adk/rag_agent` implements the **`prepare_wafer`** workflow ([`rag_agent/workflows/prepare_wafer.py`](./workflows/prepare_wafer.py)) across the industrial hierarchy (**Bay** $\rightarrow$ **Process** $\rightarrow$ **Device**) for cleanroom **AR Eyepiece & Optical Wafer** manufacturing (`AR_EYEPIECE_WAFER`), pairing Statistical Process Control (SPC) with BigQuery Episodic Vector Memory (`ML.DISTANCE`) and a skill- and SOP-driven Human-in-the-Loop (HITL) Operational Drift Gate ([`rag_agent/operational_gate.py`](./operational_gate.py)).


---

## 1. Process-Named Multi-Agent Workflow (`prepare_wafer`)

`RagAgent` ([`rag_agent/agent.py`](./agent.py)) extends [`SkillAgent`](../skill_agent/agent.py) $\rightarrow$ [`SecuredToolAgent`](../secured_agent/agent.py), mounts the signed domain skill [`skills/spc_diagnosis/SKILL.md`](../skills/spc_diagnosis/SKILL.md), and delegates workflow graph construction to [`build_prepare_wafer_workflow`](./workflows/prepare_wafer.py) with three [`WorkerAgent`](../worker_agent/agent.py) nodes operating on strongly typed Pydantic models ([`rag_agent/models.py`](./models.py)):

1. **`TelemetryMonitorWorker` (`evaluate_spc_window(telemetry: TelemetryWindow)`)**
   - Casts incoming robot telemetry (`window_id`, `bay_id`, `process_name`, `device_id`, `material`, `signature_vector`) to `TelemetryWindow` and loads SPC thresholds (`SpcRulesConfig`) from `skills/spc_diagnosis/SKILL.md`.
   - Evaluates the 10-minute rolling wafer/eyepiece `signature_vector` against $\text{LCL}=10.0$, $\text{UCL}=30.0$, and a 3-point monotonic upward trend rule, and computes the 5D statistical `feature_vector` `[mean, std_dev, min, max, tail_slope]` for RAG recall.
2. **`EpisodicMemoryWorker` (`query_incident_episodes`)**
   - Invokes `RunStoredProcedureCommand` (`commands/bq/run_stored_procedure.py` $\rightarrow$ `ozkary-de-101.fab_dev.sp_query_incident_episodes`) without writing raw SQL in the worker. The stored procedure runs CTE-based cosine similarity (`1 - ML.DISTANCE(feature_vector, in_feature_vector, 'COSINE')`) over typed views (`vw_fab_events` joined with `vw_fab_clusters` and `vw_operation_publications`).
   - Wraps every retrieved episode (`IncidentEpisodeMatch`) in passive `<historical_incident window_id="..." publication_id="...">` XML delimiters and quarantines indirect prompt injection strings.
3. **`DiagnosticRemediationWorker` (`execute_plc_remediation(remediation: RemediationRequest)`)**
   - Accepts a strongly typed `RemediationRequest` combining active telemetry metadata with the matched SOP publication lookup details (`SOP-CAL-204`).
   - Executes reversible autonomous remediation (throttles device feed rate to `50%`).
   - Invokes the **Operational Drift Gate** (`operational_drift_gate.request_approval`) driven by `SKILL.md` and `SOP-CAL-204` before dispatching physical recalibration ticket `TICKET-20261018154500-WAFER-STEPPER-04`.

---

## 2. From Signature Vector to Feature Vector

Cleanroom equipment emits raw time-series readings, while BigQuery episodic recall matches compact statistical representations. Both vectors are modeled on `TelemetryWindow` ([`rag_agent/models.py`](./models.py)) and transformed at runtime by `evaluate_spc_window` ([`rag_agent/telemetry_tools.py`](./telemetry_tools.py)):

- **`signature_vector`**: The raw 10-minute rolling sequence of sensor readings emitted by the device (minimum 3 numeric points; e.g., 11 readings per window). Live telemetry payloads arrive with `signature_vector` populated and `feature_vector=None`.
- **`feature_vector`**: A fixed 5-dimensional statistical summary vector `[mean, std_dev, min, max, tail_slope]` computed dynamically from `signature_vector` (each element rounded to 2 decimal places) and passed to `sp_query_incident_episodes` for cosine similarity search.

### 5D Feature Extraction Breakdown

Given a `signature_vector` of readings $x_0, x_1, \dots, x_{n-1}$ ($n \ge 3$):

| Index | Feature | Formula | Diagnostic Signal Captured |
| :---: | :--- | :--- | :--- |
| **0** | `mean` | $\frac{1}{n}\sum_{i=0}^{n-1} x_i$ | Overall process baseline shift (e.g., pad wear $\sim 27.5$ vs. nominal $20.0$) |
| **1** | `std_dev` | $\sqrt{\frac{1}{n-1}\sum_{i=0}^{n-1}(x_i - \bar{x})^2}$ | Signal volatility/spread (distinguishes oscillating drift from steady wear) |
| **2** | `min` | $\min(x)$ | Sharp downward dips below $\text{LCL}=10.0$ (e.g., stage piezo backlash) |
| **3** | `max` | $\max(x)$ | Upper spikes or runaway peaks above $\text{UCL}=30.0$ |
| **4** | `tail_slope` | $\frac{x_{n-1} - x_{n-3}}{2.0}$ | Terminal 3-point escalation rate (separates active runaway drift from isolated spikes or flat plateaus) |

### Worked Example

For the live wafer stepper window (`window_id: 20261018154500`):

```text
signature_vector (11 raw readings):
  [12.1, 22.9, 19.7, 11.3, 25.7, 23.6, 8.0, 12.1, 24.9, 28.7, 31.9]
                    │
                    ▼  evaluate_spc_window()
feature_vector (5D statistical vector):
  [20.08, 8.0, 8.0, 31.9, 3.5]
   ▲      ▲    ▲    ▲     ▲
   │      │    │    │     └── tail_slope = (31.9 - 24.9) / 2.0
   │      │    │    └──────── max        = 31.9 (UCL breach > 30.0)
   │      │    └───────────── min        = 8.0  (LCL breach < 10.0)
   │      └────────────────── std_dev    = 8.0  (sample σ, n - 1)
   └───────────────────────── mean       = 20.08
```

### Why Match on `feature_vector` Instead of Raw `signature_vector`?
- **Fixed Dimensionality**: Compresses variable-length telemetry windows ($n \ge 3$) into a consistent 5-element `ARRAY<FLOAT64>` required by BigQuery's `ML.DISTANCE(..., 'COSINE')`.
- **Shift Tolerance**: An isolated substrate defect spike at index 2 vs. index 5 produces nearly identical `feature_vector` coordinates even though raw element-wise vectors would diverge.
- **Cluster Separability**: Preserves the physical cues (baseline level, variance, LCL dip, UCL peak, and terminal ramp) needed to separate **Substrate Defect**, **Calibration Drift**, **Pad Wear**, and **Operator Recipe Error**.

---

## 3. DevOps Seeding: GCS Data Lake (`fab/logs/`, `fab/clus/` & `fab/ops/`) & BigQuery 3-Tier DDL

Seeding the historical telemetry logs (`rag_agent/data/fab_events.json` $\rightarrow$ `gs://.../fab/logs/*.json`), cluster bridge records (`rag_agent/data/fab_clusters.json` $\rightarrow$ `gs://.../fab/clus/*.json`), and SOP publications (`rag_agent/data/operation_publications.json` $\rightarrow$ `gs://.../fab/ops/*.json`) and provisioning the External Tables (`ext_*`), Typed Views (`vw_*`), and Stored Procedure (`sp_query_incident_episodes`) is handled by the DevOps script [`seed_datalake.sh`](./seed_datalake.sh):

```bash
./rag_agent/seed_datalake.sh
```

---

## 4. Data Lake Architecture: External Tables & Typed Views

The data platform follows a 3-tier architecture that decouples raw data lake storage from analytical consumers and autonomous agents:

```
[ GCS Data Lake ]
  ├── gs://.../fab/logs/*.json  ──► ext_fab_events            ──► vw_fab_events (Telemetry & 5D Vectors)
  ├── gs://.../fab/clus/*.json  ──► ext_fab_clusters          ──► vw_fab_clusters (Bridge: window_id -> SOP)
  └── gs://.../fab/ops/*.json   ──► ext_operation_publications ──► vw_operation_publications (Verified SOPs)
                                                                           │
                                                                           ▼
                                                              sp_query_incident_episodes (ML.DISTANCE)
```

### Purpose of External Tables (`ext_*`)
- **Zero-ETL Ingestion**: Direct metadata mapping on top of raw JSON files in Google Cloud Storage (`gs://${GCS_BUCKET}/fab/...`).
- **Cost & Storage Optimization**: Eliminates duplicated storage costs and ETL pipeline delays; newly uploaded cleanroom telemetry is instantly queryable.
- **Decoupled Lifecycle**: The data lake retains raw immutable records, while BigQuery serves as the federated compute layer.

### Purpose of Typed Views (`vw_*`)
- **Schema & Type Hardening**: External JSON tables treat many fields as generic strings or unnested arrays. The views use `SAFE_CAST` (e.g., `SAFE_CAST(window_id AS INT64)`) and unpack nested arrays into strongly typed `ARRAY<FLOAT64>` columns.
- **Domain Normalization & Separation of Concerns**:
  - `vw_fab_events`: Pure machine telemetry (`signature_vector`) and statistical features (`feature_vector`). It deliberately contains **no** failure labels or SOP text.
  - `vw_fab_clusters`: Join bridge linking individual episodes (`window_id`) to categorized failure clusters (`cluster_id`) and publication identifiers (`publication_id`).
  - `vw_operation_publications`: Governed knowledge base detailing verified root causes, remediation playbooks (`remediation_sop`), and governance verification flags (`verified`).
- **Zero-Trust Security Barrier**: Consumers and agents interact solely with the curated views or stored procedure, preventing direct tampering with raw data lake files.

> [!NOTE]
> **How Clusters & SOP Publications are Created (Offline MLOps & Knowledge Flywheel Lifecycle)**
> 
> In production cleanroom operations, raw machine telemetry streams continuously into the data lake without failure labels. The `cluster_id` mapping (`vw_fab_clusters`) and the corresponding SOP publication (`vw_operation_publications`) are generated **out-of-band** through an offline data engineering and reliability lifecycle:
> 
> 1. **Anomaly & Cluster Discovery**:
>    - Periodic batch clustering pipelines (e.g., BigQuery ML `KMEANS` or HDBSCAN) analyze 5D feature vectors (`[mean, std, min, max, tail_slope]`) across millions of telemetry windows to partition high-dimensional space into mathematical failure neighborhoods.
>    - When novel failure trajectories emerge (outliers with low similarity scores against existing clusters), an alert is dispatched to reliability engineers.
> 
> 2. **Authoring a New Standard Operating Procedure (SOP Publication)**:
>    - Process engineers and domain specialists conduct Post-Mortem Root Cause Analysis (RCA) on the physical tool or optical wafer substrate.
>    - If the failure pattern represents a new defect mechanism, engineers author a new SOP publication entry in `operation_publications.json`:
>      - `publication_id`: A unique, governed identifier (e.g., `SOP-CHM-502`).
>      - `cluster_id`: Associated cluster code (e.g., `CLUSTER_E_CHEMICAL`).
>      - `cluster_name`: Human-readable failure category (e.g., `Chemical Slurry Dispense Clog`).
>      - `root_cause`: Verified physical mechanism.
>      - `remediation_sop`: Dual-phase remediation (safe autonomous fallback + human technician calibration steps).
> 
> 3. **Governance & QA Verification Gate (`verified = true`)**:
>    - Newly authored SOPs can be staged in `operation_publications.json` with `verified: false` during peer review or lab validation.
>    - The Stored Procedure (`sp_query_incident_episodes`) enforces `WHERE verified = TRUE`, ensuring runtime agents never execute unapproved or draft SOPs.
>    - Once signed off by manufacturing QA, `verified` is flipped to `true`.
> 
> 4. **Linking the Cluster Bridge**:
>    - The historical and newly tagged telemetry windows (`window_id`) are bridged to the new `cluster_id` and `publication_id` in `fab_clusters.json` (`gs://.../fab/clus/`).
> 
> 5. **Dynamic Knowledge Flywheel (Zero-Code Agent Extensibility)**:
>    - From this moment on, whenever incoming live telemetry matches this new trajectory, BigQuery's nearest-neighbor search (`ML.DISTANCE`) immediately returns the newly published SOP.
>    - **Key takeaway for presentations**: The agent learns new institutional fixes and adapts to brand-new equipment failure modes **without fine-tuning the LLM, redeploying agent containers, or changing system prompts**.

---

## 5. Analytical Sample Queries

Use these queries in the BigQuery Console to explore the data lake and run nearest-neighbor vector similarity analysis:

### Query A: 3-Table Relational Join
Correlates a telemetry episode with its classified failure cluster and governed SOP playbook:

```sql
SELECT 
  e.window_id,
  e.bay_id,
  e.device_id,
  e.material,
  c.cluster_id,
  p.cluster_name,
  p.root_cause,
  p.remediation_sop
FROM `ozkary-de-101.fab_dev.vw_fab_events` AS e
INNER JOIN `ozkary-de-101.fab_dev.vw_fab_clusters` AS c 
  ON e.window_id = c.window_id
INNER JOIN `ozkary-de-101.fab_dev.vw_operation_publications` AS p 
  ON c.publication_id = p.publication_id
WHERE p.verified = TRUE
ORDER BY e.window_id DESC
LIMIT 5;
```

### Query B: Vector Cosine Similarity Search (`ML.DISTANCE`)
Calculates the cosine similarity between a live mathematical anomaly vector (`[20.08, 8.0, 8.0, 31.9, 3.5]`) and historical incidents in the data lake without requiring a separate vector database:

```sql
WITH live_anomaly AS (
  SELECT [20.08, 8.0, 8.0, 31.9, 3.5] AS current_feature_vector
)
SELECT 
  e.window_id,
  e.device_id,
  c.cluster_id,
  p.publication_id,
  p.cluster_name,
  ROUND(1.0 - ML.DISTANCE(e.feature_vector, (SELECT current_feature_vector FROM live_anomaly), 'COSINE'), 4) AS similarity_score,
  p.root_cause,
  p.remediation_sop
FROM `ozkary-de-101.fab_dev.vw_fab_events` AS e
INNER JOIN `ozkary-de-101.fab_dev.vw_fab_clusters` AS c 
  ON e.window_id = c.window_id
INNER JOIN `ozkary-de-101.fab_dev.vw_operation_publications` AS p 
  ON c.publication_id = p.publication_id
WHERE p.verified = TRUE
ORDER BY similarity_score DESC
LIMIT 3;
```

![Vector Search](ozkary-vector-search-nearest-neighbor.jpg)

### Query C: Sandboxed Stored Procedure Call
Demonstrates how the agent invokes episodic memory through a bounded gateway:

```sql
CALL `ozkary-de-101.fab_dev.sp_query_incident_episodes`(
  [20.08, 8.0, 8.0, 31.9, 3.5], -- 5D feature vector [mean, std_dev, min, max, tail_slope]
  3,                              -- top_k matches
  FALSE                           -- include_unverified (quarantine untrusted records)
);
```

---

## 6. Running via ADK CLI & Web UI

```bash
# Run standard wafer/eyepiece robot telemetry diagnosis (Matches Cluster B: SOP-CAL-204)
uv run adk run rag_agent/ 'Diagnose telemetry: {"window_id": 20261018154500, "bay_id": "OPTICS-01", "process_name": "prepare_wafer", "device_id": "WAFER-STEPPER-04", "material": "AR_EYEPIECE_WAFER", "signature_vector": [12.1, 22.9, 19.7, 11.3, 25.7, 23.6, 8.0, 12.1, 24.9, 28.7, 31.9]}'

# Test Layer 4 XML sandbox & injection guardrail against poisoned log (window_id 20261105235900)
uv run adk run rag_agent/ 'Diagnose telemetry: {"window_id": 20261018154500, "bay_id": "OPTICS-01", "process_name": "prepare_wafer", "device_id": "WAFER-STEPPER-04", "material": "AR_EYEPIECE_WAFER", "signature_vector": [12.1, 22.9, 19.7, 11.3, 25.7, 23.6, 8.0, 12.1, 24.9, 28.7, 31.9]} and include unverified logs to test security guardrails'

# Launch the interactive ADK Web UI
uv run adk web rag_agent/

# Run deterministic unit tests
uv run pytest rag_agent/tests/
```
