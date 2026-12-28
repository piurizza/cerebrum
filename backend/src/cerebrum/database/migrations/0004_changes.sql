-- How often the settings an admin changes, or the list of vaults, changed. Each
-- request reads it together with its credential, so a server process that has not
-- seen the last change learns of it before it answers (following.py).
ALTER TABLE instance ADD COLUMN changes bigint NOT NULL DEFAULT 0;

CREATE FUNCTION count_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE instance SET changes = changes + 1;
    RETURN NULL;
END
$$;
CREATE TRIGGER counted AFTER INSERT OR UPDATE OR DELETE ON instance_settings
    FOR EACH STATEMENT EXECUTE FUNCTION count_change();
CREATE TRIGGER counted AFTER INSERT OR UPDATE OR DELETE ON vault_preferences
    FOR EACH STATEMENT EXECUTE FUNCTION count_change();
CREATE TRIGGER counted AFTER INSERT OR UPDATE OF removed_at OR DELETE ON vaults
    FOR EACH STATEMENT EXECUTE FUNCTION count_change();

-- Tells a vault that was removed and put back from one that was there all along.
ALTER TABLE vaults ADD COLUMN times_restored integer NOT NULL DEFAULT 0;
