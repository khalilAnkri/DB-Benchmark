-- Optional configuration for the selective extension (PostgreSQL only):
-- a B-tree index on the ship date of design D, PostgreSQL's usual tool for selective lookups.
-- Add it ONLY for the 'selective_btree' campaign, and drop it afterwards (btree_drop.sql),
-- so that it does not affect any other measurement on design D.
CREATE INDEX IF NOT EXISTS lineitem_shipdate_btree ON d.lineitem (l_shipdate);
ANALYZE d.lineitem;
