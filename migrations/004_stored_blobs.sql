-- Journal Administration System - journal images stored in the database (PostgreSQL 14+)
-- Additive only: creates one new table and touches no existing data.
-- The app also creates this table automatically at start-up (init_database); run this
-- file only if you prefer to install it explicitly, for example on Supabase.
-- Signature, logo, stamp and QRIS images are small, so they live here and survive
-- Streamlit Cloud restarts (its local disk is wiped).
BEGIN;

CREATE TABLE IF NOT EXISTS stored_blobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind varchar(32) NOT NULL,
    content bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

COMMIT;
