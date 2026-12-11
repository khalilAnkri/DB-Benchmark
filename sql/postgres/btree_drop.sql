-- Remove the optional B-tree after the 'selective_btree' campaign.
DROP INDEX IF EXISTS d.lineitem_shipdate_btree;
ANALYZE d.lineitem;
