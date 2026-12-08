-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Roots server ids now derive from the capability's module path
-- (docs/adrs/2026/q4/fangorn-namespace-packages.md): roots-mlops is
-- roots-mlops-training, ogc-server-noaa is roots-geospatial-ogc-noaa, and so on.
-- Deploys register the servers under their new ids; the rows under the old ids
-- would stay in the catalogue as servers nothing answers for. Deleting a server
-- cascades to its mcp_tools rows and the overrides they carry. tool_invocations
-- keeps the old ids: it is history, and has no reference to mcp_servers.
DELETE FROM mcp_servers WHERE id IN (
    'roots-analytics','roots-artifacts','roots-openapi','roots-opensearch','roots-text-analysis','roots-geospatial','roots-spatial-analytics','roots-location','roots-stac','roots-ogc','roots-esri','roots-mlops','roots-kserve','roots-capabilities','roots-predictor','esri-server-1','esri-server-2','ogc-server-usgs','ogc-server-noaa'
);

RESET ROLE;

-- migrate:down
-- Nothing to restore: a deploy of the previous release registers its servers
-- under the old ids again, and introspects their tools.
SELECT 1;
