-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Which objects' DATA a tool call actually handed back to its caller.
--
-- dataset_lineage records the dataflow of a call (what it consumed, what it
-- produced). That is not the same question as "where did this report's figures
-- come from": a query READS its result, not the raw table it scanned. Deriving
-- that from the dataflow shape was guesswork; this records it as fact at the
-- moment the data is delivered.
CREATE TABLE IF NOT EXISTS dataset_reads (
    workspace_id        VARCHAR(255) NOT NULL,
    invocation_id       VARCHAR(255) NOT NULL,
    dataset_id          VARCHAR(255) NOT NULL,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (workspace_id, invocation_id, dataset_id)
);

CREATE INDEX IF NOT EXISTS idx_dataset_reads_invocation
    ON dataset_reads (workspace_id, invocation_id);
CREATE INDEX IF NOT EXISTS idx_dataset_reads_dataset
    ON dataset_reads (workspace_id, dataset_id);

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP TABLE IF EXISTS dataset_reads;

RESET ROLE;
