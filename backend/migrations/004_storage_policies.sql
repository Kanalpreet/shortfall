-- Shortfall document objects remain private. Storage writes are performed by
-- the trusted backend using its server-side service-role credential.
BEGIN;

DO $$
DECLARE
    bucket_is_private boolean;
    membership_function oid := to_regprocedure('public.is_organization_member(uuid)');
    objects_rls_enabled boolean;
    authenticated_can_select boolean;
BEGIN
    IF membership_function IS NULL THEN
        RAISE EXCEPTION 'Required public.is_organization_member(uuid) function is missing; apply migration 003 first';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_proc AS function_catalog
        JOIN pg_namespace AS function_schema ON function_schema.oid = function_catalog.pronamespace
        WHERE function_catalog.oid = membership_function
          AND function_catalog.prosecdef
          AND pg_get_userbyid(function_catalog.proowner) = 'postgres'
          AND function_catalog.proconfig @> ARRAY['search_path=pg_catalog, pg_temp']::text[]
    ) THEN
        RAISE EXCEPTION 'Organization membership helper is not the expected postgres-owned SECURITY DEFINER function with a fixed search_path';
    END IF;
    IF NOT has_function_privilege('authenticated', membership_function, 'EXECUTE') THEN
        RAISE EXCEPTION 'authenticated role cannot execute public.is_organization_member(uuid)';
    END IF;

    SELECT NOT bucket.public
      INTO bucket_is_private
      FROM storage.buckets AS bucket
     WHERE bucket.id = 'private-documents';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Required Storage bucket private-documents does not exist; create it as private before applying migration 004';
    END IF;
    IF bucket_is_private IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Storage bucket private-documents must remain private; migration 004 will not change bucket visibility';
    END IF;

    SELECT relation.relrowsecurity
      INTO objects_rls_enabled
      FROM pg_class AS relation
      JOIN pg_namespace AS relation_schema ON relation_schema.oid = relation.relnamespace
     WHERE relation_schema.nspname = 'storage'
       AND relation.relname = 'objects'
       AND relation.relkind = 'r';
    IF objects_rls_enabled IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'RLS must already be enabled on storage.objects';
    END IF;
    SELECT has_table_privilege('authenticated', 'storage.objects', 'SELECT')
      INTO authenticated_can_select;
    IF authenticated_can_select IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'authenticated must already have SELECT privilege on storage.objects; migration 004 does not change table-wide Storage grants';
    END IF;
END;
$$;

-- Do not let an existing policy with either migration-owned name be silently
-- retained or replaced. CREATE POLICY below will also fail atomically on a name
-- collision, leaving any pre-existing policy untouched.
CREATE POLICY private_documents_member_read ON storage.objects
FOR SELECT TO authenticated
USING (
    bucket_id = 'private-documents'
    AND CASE
        WHEN (storage.foldername(name))[1] ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        THEN public.is_organization_member(((storage.foldername(name))[1])::uuid)
        ELSE false
    END
);

-- Restrictive guard prevents any other permissive SELECT policy on
-- storage.objects from bypassing tenant checks for this bucket. Other buckets
-- continue to be governed by their own policies.
CREATE POLICY private_documents_member_read_guard ON storage.objects
AS RESTRICTIVE FOR SELECT TO authenticated
USING (
    bucket_id <> 'private-documents'
    OR CASE
        WHEN (storage.foldername(name))[1] ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        THEN public.is_organization_member(((storage.foldername(name))[1])::uuid)
        ELSE false
    END
);

-- Restrictive write guards deny authenticated writes for this bucket even if
-- another permissive policy allows them. Their predicates are true for other
-- buckets, so those buckets remain governed by their existing policies.
CREATE POLICY private_documents_no_authenticated_insert ON storage.objects
AS RESTRICTIVE FOR INSERT TO authenticated
WITH CHECK (bucket_id <> 'private-documents');

CREATE POLICY private_documents_no_authenticated_update ON storage.objects
AS RESTRICTIVE FOR UPDATE TO authenticated
USING (bucket_id <> 'private-documents')
WITH CHECK (bucket_id <> 'private-documents');

CREATE POLICY private_documents_no_authenticated_delete ON storage.objects
AS RESTRICTIVE FOR DELETE TO authenticated
USING (bucket_id <> 'private-documents');

COMMIT;
