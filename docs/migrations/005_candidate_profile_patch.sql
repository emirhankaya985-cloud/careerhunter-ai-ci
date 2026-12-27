-- Optional local owner-only configuration, separate from the existing base profile.
-- Run only on the existing private application database. No candidate data here.
CREATE TABLE IF NOT EXISTS public.careerhunter_candidate_profile_patch (
    id integer PRIMARY KEY CHECK (id = 1),
    patch_json text NOT NULL CHECK (length(patch_json) <= 12000),
    updated_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON TABLE public.careerhunter_candidate_profile_patch FROM PUBLIC;
