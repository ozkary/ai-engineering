#!/usr/bin/env bash
# ==============================================================================
# DevOps Data Lake Seeding & BigQuery 3-Tier Provisioning Script
# 1. Uploads:
#    - `fab_events.json` -> `gs://<bucket>/fab/logs/fab_events.json`
#    - `fab_clusters.json` -> `gs://<bucket>/fab/clus/fab_clusters.json`
#    - `operation_publications.json` -> `gs://<bucket>/fab/ops/operation_publications.json`
# 2. Provisions External Tables (`ext_fab_events`, `ext_fab_clusters`, `ext_operation_publications`).
# 3. Provisions Typed Views (`vw_fab_events`, `vw_fab_clusters`, `vw_operation_publications`) with SAFE_CAST.
# 4. Provisions Stored Procedure (`sp_query_incident_episodes`) using CTEs over `vw_*`.
# ==============================================================================
set -euo pipefail

# make sure to set your account
# gcloud config set account user@example.com

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ID="${GOOGLE_CLOUD_PROJECT:-ozkary-de-101}"
DATASET_ID="${BQ_DATASET:-fab_dev}"

EVENTS_EXT_TABLE="${BQ_EVENTS_EXT_TABLE:-ext_fab_events}"
CLUSTERS_EXT_TABLE="${BQ_CLUSTERS_EXT_TABLE:-ext_fab_clusters}"
OPS_EXT_TABLE="${BQ_OPS_EXT_TABLE:-ext_operation_publications}"

EVENTS_VIEW="${BQ_EVENTS_VIEW:-vw_fab_events}"
CLUSTERS_VIEW="${BQ_CLUSTERS_VIEW:-vw_fab_clusters}"
OPS_VIEW="${BQ_OPS_VIEW:-vw_operation_publications}"

STORED_PROC="${BQ_STORED_PROC:-sp_query_incident_episodes}"

BUCKET_NAME="${GCS_BUCKET:-ozkary_data_lake_${PROJECT_ID}}"

LOCAL_EVENTS_FILE="${SCRIPT_DIR}/data/fab_events.json"
LOCAL_CLUSTERS_FILE="${SCRIPT_DIR}/data/fab_clusters.json"
LOCAL_OPS_FILE="${SCRIPT_DIR}/data/operation_publications.json"

GCS_LOGS_DEST_URI="gs://${BUCKET_NAME}/fab/logs/fab_events.json"
GCS_LOGS_URI_PATTERN="gs://${BUCKET_NAME}/fab/logs/*.json"

GCS_CLUS_DEST_URI="gs://${BUCKET_NAME}/fab/clus/fab_clusters.json"
GCS_CLUS_URI_PATTERN="gs://${BUCKET_NAME}/fab/clus/*.json"

GCS_OPS_DEST_URI="gs://${BUCKET_NAME}/fab/ops/operation_publications.json"
GCS_OPS_URI_PATTERN="gs://${BUCKET_NAME}/fab/ops/*.json"

echo "=================================================================="
echo "🚀 [DevOps Seeding] Fab Logs, Clusters & Ops Data Lake + BigQuery"
echo "=================================================================="
echo "  Project ID       : ${PROJECT_ID}"
echo "  Dataset          : ${DATASET_ID}"
echo "  Local Logs File  : ${LOCAL_EVENTS_FILE} -> ${GCS_LOGS_URI_PATTERN}"
echo "  Local Clus File  : ${LOCAL_CLUSTERS_FILE} -> ${GCS_CLUS_URI_PATTERN}"
echo "  Local Ops File   : ${LOCAL_OPS_FILE} -> ${GCS_OPS_URI_PATTERN}"
echo "  External Tables  : ${EVENTS_EXT_TABLE}, ${CLUSTERS_EXT_TABLE}, ${OPS_EXT_TABLE}"
echo "  Typed Views      : ${EVENTS_VIEW}, ${CLUSTERS_VIEW}, ${OPS_VIEW}"
echo "  Stored Procedure : ${STORED_PROC}"
echo "=================================================================="

for f in "${LOCAL_EVENTS_FILE}" "${LOCAL_CLUSTERS_FILE}" "${LOCAL_OPS_FILE}"; do
  if [[ ! -f "${f}" ]]; then
    echo "❌ Error: Seed file not found at ${f}" >&2
    exit 1
  fi
done

# 1. Upload JSONL seed files to dedicated GCS folders (fab/logs/, fab/clus/, and fab/ops/)
echo "📦 [Step 1/4] Uploading fab_events.json to ${GCS_LOGS_DEST_URI}..."
gcloud storage cp "${LOCAL_EVENTS_FILE}" "${GCS_LOGS_DEST_URI}" --project="${PROJECT_ID}"

echo "📦 [Step 2/4] Uploading fab_clusters.json to ${GCS_CLUS_DEST_URI}..."
gcloud storage cp "${LOCAL_CLUSTERS_FILE}" "${GCS_CLUS_DEST_URI}" --project="${PROJECT_ID}"

echo "📦 [Step 3/4] Uploading operation_publications.json to ${GCS_OPS_DEST_URI}..."
gcloud storage cp "${LOCAL_OPS_FILE}" "${GCS_OPS_DEST_URI}" --project="${PROJECT_ID}"

# 2. Provision External Tables (ext_*), Typed Views (vw_*), and Stored Procedure (sp_*)
echo "🔨 [Step 4/4] Provisioning External Tables, Views, and Stored Procedure in ${PROJECT_ID}.${DATASET_ID}..."
read -r -d '' DDL_SQL <<EOF || true
CREATE SCHEMA IF NOT EXISTS \`${PROJECT_ID}.${DATASET_ID}\`;

-- Tier 1A: External Table for Raw Telemetry & Vectors (fab/logs/*.json) - Never queried directly
CREATE OR REPLACE EXTERNAL TABLE \`${PROJECT_ID}.${DATASET_ID}.${EVENTS_EXT_TABLE}\`
(
  \`window_id\` INT64 NOT NULL OPTIONS(description="Unique numeric UTC timestamp episode ID (YYYYMMDDHHMMSS)"),
  \`bay_id\` STRING NOT NULL OPTIONS(description="Cleanroom manufacturing bay ID (e.g. OPTICS-01)"),
  \`process_name\` STRING NOT NULL OPTIONS(description="Fab unit process name (e.g. prepare_wafer)"),
  \`device_id\` STRING NOT NULL OPTIONS(description="Robot or metrology lab equipment ID (e.g. WAFER-STEPPER-04)"),
  \`material\` STRING NOT NULL OPTIONS(description="Material substrate (e.g. AR_EYEPIECE_WAFER)"),
  \`signature_vector\` ARRAY<FLOAT64> OPTIONS(description="Raw 11-point rolling telemetry window"),
  \`feature_vector\` ARRAY<FLOAT64> OPTIONS(description="5D statistical vector [mean, std, min, max, tail_slope]")
)
OPTIONS (
  format = 'JSON',
  uris = ['${GCS_LOGS_URI_PATTERN}']
);

-- Tier 1B: External Table for Window-to-Cluster Bridge (fab/clus/*.json) - Never queried directly
CREATE OR REPLACE EXTERNAL TABLE \`${PROJECT_ID}.${DATASET_ID}.${CLUSTERS_EXT_TABLE}\`
(
  \`window_id\` INT64 NOT NULL OPTIONS(description="Classified telemetry window ID (YYYYMMDDHHMMSS)"),
  \`cluster_id\` STRING NOT NULL OPTIONS(description="Failure neighborhood ID (CLUSTER_A through CLUSTER_D)"),
  \`publication_id\` STRING NOT NULL OPTIONS(description="Foreign key to operation_publications (e.g. SOP-CAL-204)")
)
OPTIONS (
  format = 'JSON',
  uris = ['${GCS_CLUS_URI_PATTERN}']
);

-- Tier 1C: External Table for Operation Publications / SOPs (fab/ops/*.json) - Never queried directly
CREATE OR REPLACE EXTERNAL TABLE \`${PROJECT_ID}.${DATASET_ID}.${OPS_EXT_TABLE}\`
(
  \`publication_id\` STRING NOT NULL OPTIONS(description="Unique SOP publication ID (e.g. SOP-CAL-204)"),
  \`cluster_id\` STRING NOT NULL OPTIONS(description="Associated failure cluster ID"),
  \`cluster_name\` STRING NOT NULL OPTIONS(description="Failure mode neighborhood name"),
  \`root_cause\` STRING OPTIONS(description="Verified engineering root-cause diagnosis"),
  \`remediation_sop\` STRING OPTIONS(description="Standard operating procedure for remediation"),
  \`verified\` BOOL OPTIONS(description="Governance verification flag")
)
OPTIONS (
  format = 'JSON',
  uris = ['${GCS_OPS_URI_PATTERN}']
);

-- Tier 2A: Typed View over Telemetry & Vectors with explicit SAFE_CAST
CREATE OR REPLACE VIEW \`${PROJECT_ID}.${DATASET_ID}.${EVENTS_VIEW}\` AS
SELECT
  SAFE_CAST(window_id AS INT64) AS window_id,
  SAFE_CAST(bay_id AS STRING) AS bay_id,
  SAFE_CAST(process_name AS STRING) AS process_name,
  SAFE_CAST(device_id AS STRING) AS device_id,
  SAFE_CAST(material AS STRING) AS material,
  ARRAY(SELECT SAFE_CAST(x AS FLOAT64) FROM UNNEST(signature_vector) AS x) AS signature_vector,
  ARRAY(SELECT SAFE_CAST(x AS FLOAT64) FROM UNNEST(feature_vector) AS x) AS feature_vector
FROM \`${PROJECT_ID}.${DATASET_ID}.${EVENTS_EXT_TABLE}\`;

-- Tier 2B: Typed View over Cluster Bridge with explicit SAFE_CAST
CREATE OR REPLACE VIEW \`${PROJECT_ID}.${DATASET_ID}.${CLUSTERS_VIEW}\` AS
SELECT
  SAFE_CAST(window_id AS INT64) AS window_id,
  SAFE_CAST(cluster_id AS STRING) AS cluster_id,
  SAFE_CAST(publication_id AS STRING) AS publication_id
FROM \`${PROJECT_ID}.${DATASET_ID}.${CLUSTERS_EXT_TABLE}\`;

-- Tier 2C: Typed View over Operation Publications with explicit SAFE_CAST
CREATE OR REPLACE VIEW \`${PROJECT_ID}.${DATASET_ID}.${OPS_VIEW}\` AS
SELECT
  SAFE_CAST(publication_id AS STRING) AS publication_id,
  SAFE_CAST(cluster_id AS STRING) AS cluster_id,
  SAFE_CAST(cluster_name AS STRING) AS cluster_name,
  SAFE_CAST(root_cause AS STRING) AS root_cause,
  SAFE_CAST(remediation_sop AS STRING) AS remediation_sop,
  SAFE_CAST(verified AS BOOL) AS verified
FROM \`${PROJECT_ID}.${DATASET_ID}.${OPS_EXT_TABLE}\`;

-- Tier 3: Stored Procedure using CTEs over Typed Views (vw_*) for 3-Table Hybrid Vector + Relational RAG
CREATE OR REPLACE PROCEDURE \`${PROJECT_ID}.${DATASET_ID}.${STORED_PROC}\`(
  in_feature_vector ARRAY<FLOAT64>,
  in_top_k INT64,
  in_include_unverified BOOL
)
BEGIN
  WITH cte_classified_events AS (
    SELECT
      e.window_id,
      e.bay_id,
      e.process_name,
      e.device_id,
      e.material,
      e.feature_vector,
      c.cluster_id,
      c.publication_id
    FROM \`${PROJECT_ID}.${DATASET_ID}.${EVENTS_VIEW}\` AS e
    INNER JOIN \`${PROJECT_ID}.${DATASET_ID}.${CLUSTERS_VIEW}\` AS c
      ON e.window_id = c.window_id
  ),
  cte_governed_publications AS (
    SELECT
      p.publication_id,
      p.cluster_id,
      p.cluster_name,
      p.root_cause,
      p.remediation_sop,
      p.verified
    FROM \`${PROJECT_ID}.${DATASET_ID}.${OPS_VIEW}\` AS p
    WHERE in_include_unverified IS TRUE OR p.verified = TRUE
  ),
  cte_scored_matches AS (
    SELECT
      ce.window_id,
      ce.bay_id,
      ce.process_name,
      ce.device_id,
      ce.material,
      ce.cluster_id,
      p.publication_id,
      p.cluster_name,
      p.root_cause,
      p.remediation_sop,
      p.verified,
      ROUND(1.0 - ML.DISTANCE(ce.feature_vector, in_feature_vector, 'COSINE'), 4) AS similarity_score,
      ROW_NUMBER() OVER (
        ORDER BY 1.0 - ML.DISTANCE(ce.feature_vector, in_feature_vector, 'COSINE') DESC
      ) AS rn
    FROM cte_classified_events AS ce
    INNER JOIN cte_governed_publications AS p
      ON ce.publication_id = p.publication_id
  )
  SELECT
    window_id,
    bay_id,
    process_name,
    device_id,
    material,
    cluster_id,
    publication_id,
    cluster_name,
    root_cause,
    remediation_sop,
    verified,
    similarity_score
  FROM cte_scored_matches
  WHERE rn <= in_top_k
  ORDER BY similarity_score DESC;
END;
EOF

bq query --project_id="${PROJECT_ID}" --use_legacy_sql=false "${DDL_SQL}"

echo "✅ [DevOps Seeding Complete] Provisioned ext_*, vw_*, and ${STORED_PROC} in \`${PROJECT_ID}.${DATASET_ID}\`."
