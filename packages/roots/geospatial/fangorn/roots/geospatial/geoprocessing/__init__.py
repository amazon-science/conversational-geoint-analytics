"""Roots Geospatial - Compute worker for spatial operations.

This package provides an MCP server that performs geospatial transformations
on datasets stored in S3. It follows the Spark-like worker model where:

- Worker reads input datasets directly from S3
- Worker writes output datasets directly to S3
- Xylem gateway handles metadata catalog registration

Tools:
    - Buffer: Create buffer around geometries
    - Centroid: Calculate geometry centroids
    - Intersect: Find intersecting features between datasets
    - Union: Merge geometries
    - Distance: Calculate distances between features

Usage:
    roots-geospatial-geoprocessing
"""
