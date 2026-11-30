-- Apply as the Neon database owner to careerhunter_live.
-- Idempotent: creates only the encrypted CV history table defined in
-- src/careerhunter/cv_vault.py. No existing vault rows are modified.
BEGIN;

CREATE TABLE IF NOT EXISTS public.careerhunter_cv_history (
    language varchar(2) NOT NULL,
    integrity_mac varchar(64) NOT NULL,
    nonce bytea NOT NULL,
    ciphertext bytea NOT NULL,
    size_bytes varchar(20) NOT NULL,
    updated_at varchar(40) NOT NULL,
    PRIMARY KEY (language, integrity_mac)
);

COMMIT;
