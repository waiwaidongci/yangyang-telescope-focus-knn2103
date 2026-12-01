-- 巡展断网交接与恢复合并。原始扫描仍留在各站 datasets，本表只保存锁定的批次/测况范围快照、
-- 断网交接计划、恢复后的合库结果与对账，以及每个星位用到的站和缺站依据，供回读。
CREATE TABLE federation_handoffs (
    id uuid PRIMARY KEY,
    tour_id text NOT NULL,
    epoch integer NOT NULL,
    created_by uuid NOT NULL REFERENCES users(id),
    request_key text,
    parameters jsonb NOT NULL,
    -- 开算时锁定的各站批次与测况范围（含在线状态），恢复合并以同一份快照复算。
    station_snapshot jsonb NOT NULL CHECK (jsonb_typeof(station_snapshot) = 'array'),
    input_sha256 char(64) NOT NULL,
    state text NOT NULL DEFAULT 'handoff_issued'
        CHECK (state IN ('handoff_issued', 'recovered')),
    plan jsonb NOT NULL,
    recovery jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    recovered_at timestamptz,
    UNIQUE (created_by, request_key),
    CHECK ((state = 'recovered') = (recovery IS NOT NULL AND recovered_at IS NOT NULL))
);
CREATE INDEX federation_handoffs_recent ON federation_handoffs (created_at DESC, id DESC);
CREATE INDEX federation_handoffs_tour ON federation_handoffs (tour_id, epoch, id DESC);
