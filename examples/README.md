# Example LandXML data

Two small files to try the plugin with. They are the same invented road, split the way design and survey usually arrive:

| File | Holds |
|---|---|
| `demo_road.xml` | Alignment `Demo Road` (3,020 m, with spirals and curves), design and existing-ground profiles, 152 cross-sections with pavement layers, superelevation and speed stations. No surface. |
| `demo_terrain.xml` | Existing ground `EG`: a TIN of 2,430 points and 4,664 triangles on a 50 m grid. |

Everything in them is synthetic: names, coordinates and terrain. They follow Civil 3D's layout and write **northing first**, as Civil 3D does. They declare metres horizontally, and no vertical unit and no coordinate system, as many real exports do. Any CRS you choose only exercises the tools; it doesn't place the road anywhere real.

`tools/guide/make_demo_landxml.py --split` makes both files, and `tests/test_examples.py` checks them and the results below.

## A first run

Choose a metre-based projected CRS wherever a tool asks for one (the results below used EPSG:32737), and **Swap X / Y** as the coordinate interpretation, because the files are northing first.

1. **Inspect LandXML** on each file. It lists the contents above, and warns that the vertical unit and the CRS are not declared.
2. **LandXML TIN to GeoTIFF** on `demo_terrain.xml`, resolution 5. Elevations run from 1452.57 to 1537.12.
3. **Extract LandXML Alignments to Lines** on `demo_road.xml`. One alignment, lying on the ground raster.
4. **Prepare LandXML from Geometry and Terrains**: the road as the primary file, the terrain as the existing ground, vertical units set to metres, and the confirmation ticked. Both profiles and all 912 section surfaces are preserved, with no coverage gaps. The new file holds road and ground together.
5. **Corridor Section Quantities** on `demo_road.xml`, vertical unit set to metres. Cut 116,042 m³ and fill 164,911 m³. Without the vertical unit the tool stops: it doesn't guess one.
6. **Export 3D Scene and Viewer (Roads and Terrain)** on the prepared file from step 4, with the surface `Prepared Existing Ground` (the name step 4 gives it) and the corridor `Demo Road`, shows the road on its ground.

The road is deliberately imperfect, so **Geometric Design Review** finds things to report.

## Smaller fixtures

The files under `tests/fixtures/` exercise single structures and are used by the test suite:

- `tests/fixtures/openroads/terrain_minimal.xml` reproduces an OpenRoads-style TIN and breakline structure with US survey foot horizontal units.
- `tests/fixtures/civil3d/road_minimal.xml` exercises alignment, vertical profile, cross-section and terrain parsing with metre units.
- `tests/fixtures/generic/multiple.xml` exercises multiple alignments and surfaces with an unidentified exporter.

With `road_minimal.xml`, **Extract LandXML Profiles** at vertical exaggeration 4 gives a graph whose final plotted Y is 8 while the source elevation stays 2, and a control layer of five labelled VPC/VPI/VPT points whose curve VPI reports K 3.75.

## With your own files

Inspect first, choose the CRS and any coordinate operation from verified project metadata, and compare the output with known control. If vertical units are undeclared, verify the profile grades and K values before using them for design.

Real Civil 3D and OpenRoads project exports used during development are not bundled. Keep project data outside Git unless it is cleared for redistribution. See the main [README](../README.md) for installation, test commands and current limitations.
