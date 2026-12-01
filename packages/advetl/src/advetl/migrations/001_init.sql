-- advetl control schema, version 1. Runs with search_path set to the control schema.

CREATE TABLE run (
    run_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    load_id         text UNIQUE,
    command         text NOT NULL,
    args            jsonb NOT NULL DEFAULT '{}',
    status          text NOT NULL DEFAULT 'running'
                    CHECK (status IN ('running', 'succeeded', 'partial', 'failed')),
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    host            text,
    advetl_version  text,
    model_sha       text,
    tables_planned  int,
    tables_ok       int,
    tables_failed   int,
    rows_total      bigint,
    bytes_total     bigint,
    error           text
);

CREATE TABLE table_load (
    load_pk         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id          bigint NOT NULL REFERENCES run,
    source_db       text NOT NULL,
    source_schema   text NOT NULL,
    source_table    text NOT NULL,
    hive_table      text NOT NULL,
    mode            text NOT NULL CHECK (mode IN ('full', 'incremental', 'snapshot')),
    mode_reason     text,
    status          text NOT NULL DEFAULT 'running'
                    CHECK (status IN ('running', 'written', 'registered', 'committed', 'empty',
                                      'failed', 'rolled_back', 'purged')),
    window_lo       timestamptz,          -- exclusive; NULL for full and snapshot loads
    window_hi       timestamptz NOT NULL, -- source snapshot time
    watermark_new   timestamptz NOT NULL, -- min(window_hi, oldest in-flight writer start)
    load_date       date NOT NULL,
    staging_path    text,
    hdfs_path       text,
    rows            bigint,
    bytes           bigint,
    files           int,
    source_epoch    jsonb NOT NULL,
    schema_hash     text NOT NULL,
    started_at      timestamptz NOT NULL DEFAULT now(),
    written_at      timestamptz,
    registered_at   timestamptz,
    finished_at     timestamptz,
    error           text,
    UNIQUE (run_id, source_db, source_schema, source_table)
);
CREATE INDEX table_load_tbl_ix ON table_load (source_db, source_schema, source_table, load_pk DESC);
CREATE INDEX table_load_open_ix ON table_load (status) WHERE status IN ('running', 'written', 'registered');

CREATE TABLE watermark (
    source_db         text NOT NULL,
    source_schema     text NOT NULL,
    source_table      text NOT NULL,
    watermark         timestamptz NOT NULL,
    last_load_pk      bigint NOT NULL REFERENCES table_load,
    last_full_load_pk bigint REFERENCES table_load,
    source_epoch      jsonb NOT NULL,
    schema_hash       text NOT NULL,
    updated_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_db, source_schema, source_table)
);

-- Latest load and watermark per table (advetl status).
CREATE VIEW v_table_status AS
SELECT DISTINCT ON (l.source_db, l.source_schema, l.source_table)
       l.source_db, l.source_schema, l.source_table, l.hive_table, l.mode, l.mode_reason, l.status,
       l.rows, l.bytes, l.files, l.finished_at, w.watermark, now() - w.watermark AS lag, l.error
FROM table_load l
LEFT JOIN watermark w USING (source_db, source_schema, source_table)
ORDER BY l.source_db, l.source_schema, l.source_table, l.load_pk DESC;
