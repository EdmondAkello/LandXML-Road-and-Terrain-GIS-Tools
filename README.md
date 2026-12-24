# LandXML Road & Terrain GIS Tools

![A synthetic road in the plugin's offline 3D viewer: the road on its cut and fill, over vegetated terrain](docs/readme/cover.jpg)

[![QGIS plugin](https://img.shields.io/badge/QGIS%20plugin-LandXML%20Road%20%26%20Terrain-589632?logo=qgis)](https://plugins.qgis.org/plugins/landxml_tin_to_geotiff/)
[![tests](https://github.com/EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools/actions/workflows/tests.yml/badge.svg)](https://github.com/EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools/actions/workflows/tests.yml)
![QGIS 3.44 – 4.x](https://img.shields.io/badge/QGIS-3.44%20%E2%80%93%204.x-589632)
[![Release](https://img.shields.io/github/v/release/EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools)](https://github.com/EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools/releases)
![License GPL-2.0-or-later](https://img.shields.io/badge/license-GPL--2.0--or--later-blue)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23402501.svg)](https://doi.org/10.5281/zenodo.23402501)

> **Road design, site grading and 3D review in QGIS 3.44 and 4, with Civil 3D and OpenRoads LandXML: read terrain, alignments, profiles and corridors; design a road from plan to corridor; quantify earthworks; check the geometry against Kenya RDM 1.3 or AASHTO 2018; and share the design as an offline 3D scene that reviewers comment on.**

**Install:** in QGIS, *Plugins › Manage and Install Plugins*, search **LandXML Road & Terrain**, or *Install from ZIP* with a [release](https://github.com/EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools/releases) zip. No extra Python packages.

## Roads

| Profile design and review | Corridor cross-sections |
|---|---|
| ![Profile Viewer, Design tab: PVIs, curves from the standard's K values and advisories](docs/user-guide/figures/fig_design_chart.png) | ![Profile Viewer: design and existing profiles with cut and fill, and a corridor cross-section](docs/user-guide/figures/fig_viewer_sections.png) |
| **Geometric design review (A3 sheet)** | **Road Design Report** |
| ![A3 plan and profile sheet from the geometric design review](docs/user-guide/figures/fig_review_sheet.png) | ![Road Design Report: plan with curves and spirals](docs/user-guide/figures/fig_report_plan.png) |

Draw the alignment in the **Plan Editor**, design the profile in the **Profile Viewer** (an optimised first profile from the ground, with climbing-lane and escape-ramp advisories), build the corridor in the **Corridor Section Editor** (RDM 1.3 and AASHTO templates, superelevation, widening, pavement build-ups) and send each stage to Civil 3D or OpenRoads. A **Workflow** panel leads from plan to export.

## Site grading

| Cut and fill from the TIN | Platforms in 3D |
|---|---|
| ![Site grading cut and fill depth map](docs/user-guide/figures/fig_grading_map.png) | ![Two graded platforms and a pond in the 3D viewer, with platform levels](docs/readme/grading_3d.jpg) |

Exact cut and fill from Civil 3D volume surfaces or design and existing-ground surfaces (each triangle integrated, no grid), platform levels and falls, basin stage–storage, earthwork balance and revision comparison; design surfaces from shapes and DEM to LandXML TIN.

## 3D scenes and design review

| Drive through a finished design | Review comments on the model |
|---|---|
| ![Driver's view of a finished corridor, painted with the design's own lane and shoulder widths](docs/readme/drive.jpg) | ![Review comments pinned to the road, a stretch comment and the comment card](docs/readme/review.jpg) |

Every scene is one offline `viewer.html` that opens in any browser: terrain, designs, structures, water and vegetation, a drive-through, a section cut and A3 sheets. Reviewers pin comments, stretches and sketches on the model and send the file back; **Load Review Comments** and **Answer Review Comments** bring them into QGIS and return the designer's replies. A finished corridor needs no settings: the road is painted with the design's own widths.

All images are from the synthetic demonstration road and site in the user guide.

**Highlights**

- **Click to view:** pick an alignment on the map to see its design and existing profiles, cut and fill depths and corridor cross-sections, or locate any station and offset (station equations included).
- **Geometric design review:** horizontal and vertical curves, sight distance, superelevation, phasing and barrier warrants against Kenya RDM 1.3 (2025) or the AASHTO Green Book 2018 (metric or US customary), with A3 plan and profile sheets and recommended PVIs.
- **Earthworks from the TIN:** exact cut and fill from volume surfaces (each triangle integrated, no grid), corridor mass haul, stage–storage and platform checks; on a private two-site project the grading tools reproduced Civil 3D's cut and fill summaries within 0.005 m³.
- **Civil 3D and OpenRoads:** both vendors' LandXML, including separate geometry and terrain exports and US survey feet; the CRS and units are taken only from what the file or the user declares.
- **Standards as data:** criteria in editable JSON files, so another standard is a copy and an edit.

[User guide](docs/user-guide/user-guide.html) · [Processing tools](#processing-tools) · [Changelog](CHANGELOG.md) · [Cite](#citation)

A QGIS Processing provider for inspecting and importing LandXML terrain and road-design data. Written by **Edmond Akello**, with Bentley OpenRoads support, the shared LandXML parser, the QGIS 4 port, the LandXML preparation tool, the AASHTO US customary criteria and the earthwork volume units contributed by **Cole Winstead**. Licensed under GPL-2.0-or-later.

The **[User Guide and Technical Manual](docs/user-guide/user-guide.html)** for version **1.12.0** covers installation, every tool, the design review and the computation methods, with figures from a synthetic demonstration road. A [PDF edition (1.12.0)](docs/user-guide/LandXML_Road_and_Terrain_GIS_Tools_v1.12.0_User_Guide.pdf) is included; the previous PDF editions ([1.11.0](docs/user-guide/LandXML_Road_and_Terrain_GIS_Tools_v1.11.0_User_Guide.pdf), [1.10.0](docs/user-guide/LandXML_Road_and_Terrain_GIS_Tools_v1.10.0_User_Guide.pdf), [1.9.2](docs/user-guide/LandXML_Road_and_Terrain_GIS_Tools_v1.9.2_User_Guide.pdf)) remain available. Source and figure scripts are in `docs/user-guide` and `tools/guide`. The HTML guide is also installed with the plugin and opens offline from **Plugins → LandXML Road & Terrain → User Guide** and from each tool's **Help** button.

## Compatibility and validation

- **Version 1.12.0 (QGIS 3.44 and QGIS 4):** 514 tests (parser, earthworks, grading, corridor design and build, road paint, review comments, 3D scenes and the viewer template, criteria, Processing, preparation, widgets, GUI and locator) pass on QGIS 3.44 and in the CI containers on QGIS 3.44.15 and 4.2.3; on QGIS 4.4 two Processing widget tests do not pass in 1.12.0: the name and style pickers appear as plain text boxes there (fixed on `main`, unreleased). The design pipeline (Plan Editor → Profile Viewer → Section Editor → corridor build → Civil 3D and OpenRoads stages) and every road tool on each stage's file were audited on a private 7 km road on a 30 m DEM; a corridor built in the plugin imported into Civil 3D, and a 63 km corridor (3,190 sections) builds, writes and prices in about ten seconds. The review round trip (comments, sketches, saved copy, reply from QGIS, merge) was run in Chrome. Release ZIP checks include Bandit, detect-secrets and flake8.
- **Version 1.11.0 (QGIS 3.44 and QGIS 4):** 325 tests (parser, earthworks, grading, edges, 3D scenes and the viewer template, criteria, Processing, preparation, widgets, GUI and locator) pass in the CI containers on QGIS 3.44.15 and 4.2.3, the 160 parser and earthworks tests pass without QGIS, and Bandit passes. Large-file reading was checked on a private 1.7 GB Civil 3D export, and the road tools on two private corridor exports (same outputs as 1.10.0, four to seven times faster). 3D scenes and feasibility roads were run on private road and site-grading exports with 30 m DEMs. Release ZIP checks include Bandit, detect-secrets and flake8.
- **Version 1.10.0 (QGIS 3.44 and QGIS 4):** 249 tests (parser, earthworks, grading, criteria, Processing, preparation, GUI and locator) pass in the CI containers on QGIS 3.44.15 and 4.2.3, and Bandit passes. The full build was checked on Windows QGIS 3.44.6. The grading tools reproduced the Civil 3D cut/fill summaries of a private two-site project within 0.005 m³ from its volume surfaces, and within 0.001 m³ from its design and existing-ground surfaces. Earlier 1.10.0 development checks: 158 parser, earthworks, criteria, Processing, preparation, GUI and locator tests pass on Windows QGIS 3.44.9 and 4.2.3. The locator supports map clicks, manual engineering station input and source-unit offsets. Its coordinate label and help match the Processing tools. Release ZIP checks include Bandit, detect-secrets and flake8;
- **Earlier versions (1.5.0 to 1.9.1):** their validation notes are in [HISTORY.md](HISTORY.md#validation-of-earlier-versions-150-to-191).
- **Autodesk Civil 3D:** standard LandXML road and terrain entities are covered by synthetic regression fixtures. The upstream project documents earlier validation against a large Civil 3D export; that file is not in this repository and the result is not reproduced by this test suite.
- **Bentley OpenRoads Designer:** terrain and breakline structures were examined in private LandXML 1.2 exports and reproduced in a committed synthetic fixture. A private OpenRoads alignment/profile export also produced a partially covered 3D centerline in QGIS 3.44.3 with the requested coordinate swap. This is a runtime check, not a survey-control validation; the private file is not redistributed. OpenRoads corridor exports remain untested.

## OpenRoads Designer

**OpenRoads Designer → Export LandXML → QGIS LandXML Road & Terrain GIS Tools → Inspect LandXML → import terrain, alignment, profile, or features.**

The plugin reads exported LandXML. It does **not** parse DGN files or proprietary Bentley data. Export the entities needed for the QGIS workflow, inspect the file first, and compare results with known survey control. Bentley lists LandXML among OpenRoads Designer's export formats: [Bentley product documentation](https://www.bentley.com/products/openroads-designer/).

The examined OpenRoads terrain exports contain `Surfaces/Surface/Definition/Pnts` and `Faces`, plus `SourceData/Breaklines/Breakline/PntList3D`. Breaklines carry `Feature@code` and `Property` IDs, but no source feature name. The importer retains that code, breakline type and IDs without treating IDs as names. The exports declare `USSurveyFoot` but omit a CRS and vertical unit. The structural comparison is in [docs/openroads-sample-audit.md](docs/openroads-sample-audit.md).

### Separate geometry and terrain exports

Use **Utilities → Prepare LandXML from Geometry and Terrains** to turn separate exports into one input for the existing tools:

**Large files.** Prepare LandXML rewrites only what it changes: TIN points, faces and contours are copied byte for byte from the source files without being loaded, and only the terrain within the section width of the alignments is indexed for sampling. It still reads the selected terrain surfaces once in full (to fingerprint them), so memory follows the size of the terrain surface you sample, not of the file. Prepare is a road-workflow tool; the grading tools do not need it, and accept existing ground from a separate file directly.

1. Select the alignment/profile export as **Primary geometry/profile LandXML**. Leave the alignment blank to prepare all supported alignments.
2. Supply optional **Existing-ground terrain LandXML** and **Proposed terrain LandXML** files. A single surface is selected automatically; choose a surface when a file has several. To use an embedded terrain, leave its file blank and select its surface from the dropdown. Leaving both fields blank supplies no terrain for that role.
3. Verify that all files already share coordinates, units and vertical datum. Choose explicit shared units where declarations are missing, and confirm coordinate/datum agreement. Conflicting declarations are rejected; the tool does not swap axes, reproject or convert units.
4. Choose a new output LandXML. Defaults are 5 source units between profile samples, 20 between cross-sections, and 50 to either side. Adjust these distances for feet or metres and your project requirements.
5. Use the prepared file with the Profile Viewer, Road Design Report, Geometric Design Review, section sheets, profile/corridor quantities, or surface cut/fill. The original design profile and other primary-file data remain intact.

Complete LandXML files can still go straight into the existing tools. Preparation also accepts complete inputs without separate terrains and preserves existing profiles and section surfaces. With terrain inputs selected, it fills missing surface profiles and missing section surfaces at the requested stations. Re-running a prepared file reuses generated records; changed terrain data under a generated name is rejected rather than silently retaining stale samples.

Sampling interpolates the original visible TIN triangles, retaining triangle-edge crossings and skipping hidden faces. Profile gaps remain separate parts. A section with disconnected coverage is omitted for that terrain; continuous sections are clipped to terrain edges and logged. Missing section stations interrupt earthworks volume integration. Cross-section quantities still use sampled average end areas: inspect coverage warnings and exclude unsampled gaps between stations before relying on quantities. These are terrain-derived sections, not reconstructed corridor templates, pavement layers or design PVIs. Generated XML includes provenance and profile-part grouping metadata; other software may display disconnected profile parts as separate profiles.

### Combining files of one project

**Combine LandXML Files** joins two or more LandXML files into one: lots end to end, a main road and its side roads, a road and its drainage, survey batches, or one design split over several exports.

1. Choose the **base file** (its header and names are kept) and the files to add. The files must share one reference frame: units, coordinate system, datums and axis order are compared first, and any disagreement stops the run. Nothing is converted, moved or swapped.
2. Run with **Check only** to see the report. Identical objects are kept once; objects that differ under one name are listed as conflicts.
3. When there are conflicts, write a choice for each into the decisions file (JSON) and run again with it. An object kept beside another of the same name is tagged with its file (`CL1 [Lot 2]`) and the references to it follow.

Surfaces are never merged, alignments are never joined end to end and cross-sections of two files are never mixed; the report gives the level difference where surfaces overlap and the gap, bearing and station differences where alignments meet. Every object of every file has a line in the objects table.

## Processing tools

| Group | Tools |
| --- | --- |
| 1. Inspect and prepare | Inspect LandXML; Prepare LandXML from Geometry and Terrains; Combine LandXML Files |
| 2. Road design extraction | Labeled vertical profile graph, optional map profile overlay and VPC/VPI/VPT controls with vertical exaggeration; 3D centerlines; cross sections and optional points; station points; Complete Road Design to GeoPackage |
| 2. Road design extraction | Horizontal alignments |
| 3. Terrain conversion | TIN to GeoTIFF |
| 4. Surface extraction | TIN surface boundary; feature lines; breaklines |
| 5. Earthworks and quantities | Profile Cut/Fill Analysis (existing vs design); Corridor Section Quantities (cut/fill, materials, side slopes for grassing, mass haul); Surface Cut/Fill (TIN difference) |
| 6. Design review | Load and Answer Review Comments (3D Viewer); Geometric Design Review: alignment phasing, sight distance, vertical and horizontal curves, grades, superelevation and barrier warrants against Kenya RDM 1.3 (2025) or AASHTO 2018 (metric or US customary), with recommended PVI changes for Civil 3D |
| 7. Reports and sheets | Cross-Section Sheets and Report; Road Design Report: plan, curvature, gradient, long-section and superelevation diagrams with element tables, and an optional design review; Setting-Out Data: geometry schedule, key points and PIs, centreline coordinates, bearings and levels at an interval, feature-line offsets (Excel, HTML, total-station CSV) |
| 8. Site grading (land development) | Grading Quantities (exact volumes from a volume surface, or from design and existing-ground surfaces, with a Civil 3D check); Platform Levels and Falls; Basin Stage–Storage; Earthwork Balance; Grading Revision Comparison; Grading Edge Analysis (walls and batters); Surface Classes; Site Grading Report; Export 3D Scene |
| 9. Corridor design | Create Corridor Section Project; Build Corridor from Section Project (cross-sections, finished and datum surfaces, feature lines, quantities and bill of quantities); Export Design for Civil 3D or OpenRoads (by Stage); Export Roads to LandXML (lines to alignments and profiles); Export LandXML to DXF (alignments with stations, feature lines, TIN surfaces as 3D faces) |

The numbered groups suggest a typical workflow; run only the tools you need. Algorithm IDs are unchanged, so existing Processing models and scripts keep working.

**Input units.** Every dimensional Processing input states its basis (source horizontal, source elevation, output CRS, selected volume or criteria speed). Desktop dialogs replace that basis with the actual unit, such as `Table station interval [ftUS]`, `Flag fills deeper than [ftUS]` and `Grid cell size [m]`, and update when you change files, CRS or unit choices. Mixed horizontal/vertical units are shown separately; unknown units are labelled `unknown`. These labels do not convert entered numbers or defaults. Scripts, batch jobs and models retain the same parameter IDs and numeric meanings. Intervals/ranges use continuous internal source stations; slopes/grades are ratios or percentages, not lengths.

Cross-section area numbers retain their source horizontal × elevation units: matching feet display ft²/ftUS²; mixed or undeclared elevation units display the actual product (for example ft·m or ft·unknown).

**Customary-unit scenes and structures.** Scene rendering converts elevation units to horizontal units before vertical exaggeration. Viewer stations use the source file's 100-foot or 1000-metric notation even after reprojection, and foot paths offer mph driving speeds. Structure schedules follow the same stationing; plain spans use output horizontal units and rises/inverts source elevation units. CSV headings may explicitly specify `_m`, `_mm`, `_ft`, `_ftUS`, `_in` or `_yd` (including legacy `DiameterMM`); these are converted explicitly. A bare diameter is no longer guessed to be millimetres from its magnitude: add a unit suffix to old schedules that relied on that guess. Concept covers, slabs, walls and parapets keep their physical metre-based sizes in customary projects. Synthetic crossfalls and batters account for mixed units; approximate concept volumes are labelled CY for foot-based outputs. Verify concept structures against the drainage/structural design.

**DEM elevations.** A DEM's declared band unit is converted explicitly to the scene's elevation unit. Choose **Vertical unit** when the LandXML does not declare it (or for a raster-only scene), and **Raster elevation unit** for DEMs without band-unit metadata; that choice applies to unlabelled DEMs, while declared band units take precedence for each raster. Unknown or unsupported elevation units are refused. Changing a horizontal CRS does not by itself convert elevations or establish a vertical datum. Regenerate older scenes and drawings to apply the corrected unit behavior.

**Project settings.** After a successful run from a Processing dialog, each tool remembers its input files, alignment/surface/profile selections, units, intervals, coordinate settings and design criteria in the current QGIS project. Save the project (`.qgs` or `.qgz`) to retain them after closing QGIS. Reopening that tool restores its inputs; explicit inputs supplied by Processing history take precedence. Tools keep separate settings, and a new project starts with defaults. Output destinations and the Prepare LandXML coordinate/datum confirmation are not remembered. Failed or cancelled runs do not replace saved settings. Scripts, models and batch runs retain their normal parameter behavior.

Outside the Processing Toolbox, one toolbar button (menu **Plugins → LandXML Road & Terrain**) lists, each with its own icon, the **Workflow** panel, the **Plan Editor**, **Corridor Section Editor** and **Grading Editor** docks, the **LandXML Profile Viewer** dock and **Pick Alignment Profile on Map** (menu **Plugins → LandXML Road & Terrain**) show existing-ground and design profiles for an alignment you click in the map.

**Inspect LandXML** reports vendor/evidence, version, horizontal and vertical units, declared CRS, axis-order uncertainty, surfaces with point/face counts, alignments, profiles, cross sections, breaklines, feature lines, source bounds, elevation range and warnings. It can save JSON. Inspection never changes coordinates.

The Complete Road Design export writes an engineering GeoPackage and optional GeoTIFF/contour outputs. `alignment_elements` retains radius, curve length, spiral length and direction per element. Profiles and profile controls are **schematic drawings in the output CRS**, stacked below the exported plan and terrain bounds with a clear gap between drawings. The longest profile is scaled to the larger project dimension; station/elevation attributes retain source values and units. Placement includes control points, so a curve's VPI also stays clear of the plan. With profiles alone, source alignment geometry provides the placement bounds; without any plan geometry, the tool warns and retains station/elevation graph coordinates without a map CRS. Breakline and feature-line layers preserve source names/descriptions when present, surface name, type, code and source IDs. When multiple surfaces are present, the exporter processes all unless a name is selected.

**Automatic output selection.** Leave the Include options enabled to export all available data. Complete Road Design skips outputs with no exportable features after applying alignment/surface filters and checking dependencies; absent profiles, sections or terrain do not require manually unchecking options. Empty layers are omitted from the saved package and from QGIS, and skipped outputs are reported in the Processing log. Uncheck an option to exclude available data. Invalid-data errors and warnings remain in effect. No engineering GeoPackage is retained when no engineering vector layers are produced; DEMs remain available independently. Contour GeoPackages with no lines at the requested interval are omitted.

**Large raster grids.** TIN to GeoTIFF, Complete Road Design and Surface Cut/Fill have a **Warn above grid size (million cells; 0 = disable)** setting, defaulting to 250 million cells. Above it, the Processing log warns with the cell count and minimum grid memory, then continues. This is a warning threshold, not a size limit. Temporary arrays and surface comparisons use additional RAM; increase the pixel size if memory is insufficient. Set the threshold to 0 to disable this warning.

**Automatic terrain filenames.** Complete Road Design keeps the XML basename and adds the embedded surface name and a supported role to its DEM and contour GeoPackage filenames. For example, `combined.xml` with surfaces `EG` and `FG Road` produces `combined_Existing_Ground_EG_DEM.tif` and `combined_Finished_Grade_FG_Road_DEM.tif`, with matching `_Contours.gpkg` names. Names/descriptions, explicit surface state and Prepare LandXML role metadata supply the labels; generic design/proposed surfaces are not assumed to be finished grade, and conflicting roles remain unlabelled. Invalid filename characters are replaced, missing names use `surface_01` etc., and colliding names receive numeric suffixes. The mixed engineering package stays `<XML basename>_GIS.gpkg`, with its existing table names. Other tools retain the output paths you choose. Previously generated files are not renamed; update any scripts that expect the former numbered DEM/contour filenames.

**Load the complete package into QGIS.** Complete Road Design enables **Load exported layers into the project** by default. After a successful run, QGIS adds the generated engineering GeoPackage layers, retained DEMs and contour layers to the run's project. Disable it to export files only. Disabled outputs and temporary DEMs created only for contours are not loaded. Failed/cancelled exports do not queue partial results, and runs without a project still export normally. Loaded layers retain the source XML link for the Profile Viewer. Profile drawings appear beside the exported project; their geometry is schematic, not a surveyed road location. Placement considers this export, not unrelated layers already in the QGIS project.

For files generated by Prepare LandXML, automatic terrain filenames use the original surface name preserved in preparation metadata, with the generated name as a fallback. The preserved source filename also contributes role evidence: a proposed terrain from a named finished-surface export can be labelled finished grade, while datum/subgrade stays distinct. Role wording already present in the original surface name is not repeated.

### Profile graphs and labels

In **Extract LandXML Profiles**, choose a **Profile graph lines** output and a **Profile control points** output, then load both result layers. The graph line is labeled with its profile name. The point layer contains source `PVI` controls labeled **VPI**, plus calculated **VPC** and **VPT** points for each supported parabolic curve. Point labels show source station (formatted `0+000.00` when the file declares metric units, `0+00.00` for feet or undeclared units) and elevation, incoming/outgoing tangent grades (`G1`/`G2`), and **K** at a parabolic VPI. Both layers include a `label_text` field; to restore a hidden label in QGIS, choose **Layer Properties → Labels → Single Labels → `label_text`**. Select the control-point output explicitly to create those points.

**Vertical exaggeration** defaults to 1. A value such as 10 multiplies the plotted Y coordinate of the graph and control points by 10; the `elevation` field and `Elev` label still show the source elevation, and `plot_elevation` records the scaled point Y. X remains source station. These graph coordinates have no map CRS and are not road-map locations. This parameter belongs to the individual profile extraction tool; Complete Road Design automatically scales and places its schematic drawings beside the project while preserving source station/elevation attributes.

To see the profile **near its actual alignment in the map**, choose **Map profile lines** and optionally **Map profile control points** in the same tool. Select the same **Coordinate interpretation** and **Output CRS** that place your horizontal alignment correctly. For example, an OpenRoads export that needs **Swap X / Y** for the alignment needs the same choice here. The map outputs use the alignment's stationing, draw the profile to the left of the road at the chosen **Map profile offset** (negative values place it on the right), and carry the same labels and elevation attributes. Vertical exaggeration scales the elevation change around the profile's first elevation and adds it to that offset. The offset is in the source horizontal units; the default is 100. Profile parts outside the horizontal alignment's station range are clipped. These are **schematic plan-view graphics**, not surveyed road features or a true elevation axis. Use **Create 3D Road Centerlines** for an alignment at its actual X/Y location with profile elevation as Z. The map outputs require an explicitly selected CRS; the graph outputs remain available without one.

[FHWA defines K](https://highways.fhwa.dot.gov/safety/speed-management/speed-concepts-informational-guide/chapter-4-engineering-and-technical) as parabolic curve length divided by the absolute algebraic difference between grades in percent. Here K is in source station units per 1% grade change. A flat curve has no finite K and receives no K label. If horizontal or vertical units are undeclared or differ, verify the computed grades and K before design use; the plugin does not convert vertical units.

**DEM to LandXML TIN** (Terrain conversion) converts a DEM in a projected CRS to a LandXML TIN: adaptive (large triangles on even ground, small where it bends, within a vertical tolerance of every cell centre, crack-free, every point a DEM cell centre) or a regular grid, for the whole DEM, an extent or mask polygons, with an optional triangle limit. The elevation unit comes from the DEM or an explicit choice, never by assumption.

**Test scenarios.** `tests/scenarios` builds land-development and road scenarios on any projected DEM (sites are found by terrain slope) and runs every tool on them; see `tests/scenarios/README.md`.

## Choosing surfaces, alignments and profiles

Name fields in every tool are editable dropdowns that list the names found in the selected LandXML file (surfaces, alignments, design and surface profiles, or cross-section surfaces), refreshed when you change the file. You can also type: matching is case-insensitive and accepts a unique part of a name, so `ogl` finds `OGL-LOT_REV 0`. A name that is not found is reported with the list of available names. In scripts and models these parameters stay plain text.

Blank surface names are filled from evidence in the file, and the choice is printed in the log. Surface Cut/Fill uses a Civil 3D volume-surface pair if one is recorded. Otherwise the base is the surface named in an existing-ground profile and the comparison is a `Roadway` corridor surface, preferring the datum/bottom surface for earthworks. Section tools use the same rule for section surfaces.

## Profile Viewer: click to view profiles

Press **Pick Alignment Profile on Map** and click an alignment line (or station points, cut/fill segments, cross-sections — any layer with an `alignment_name` or `alignment` field). The dock opens the alignment's long-section with the clicked chainage marked:

- **Existing vs design:** the longest existing-ground `ProfSurf` and the first design `ProfAlign` are chosen by default; any profile can be selected for either role, and **Other profiles** overlays the rest (for example option surfaces).
- **Cut/fill:** the area between the lines is shaded (fill green, cut orange), with a depth panel below, VPIs labelled with K values, and black dots at cut↔fill transitions. A table lists every cut/fill segment; selecting one zooms to it and marks its deepest point.
- **Interaction:** hover for chainage, both elevations and depth; the same chainage is marked on the map. Wheel to zoom, drag to pan, double-click to fit, click to centre the map there. **Grade tol.** treats small depths as on grade so ground noise does not create transitions; **Exclude** removes structure ranges such as bridges (`1200-1450; 2010-2030`).
- **Export:** PNG, SVG, PDF (A3 landscape), clipboard image, station table CSV at any interval, cut/fill segment CSV, and a self-contained HTML report.
- **Cross-sections tab:** when the alignment has corridor sections, the tab shows the section nearest the clicked chainage (or follows the cursor), with ◀ ▶ navigation, vertical exaggeration and PNG, SVG or PDF-sheet export. Stepping through sections moves the profile and map markers.

Layers created by this plugin's Processing tools remember their LandXML file as a layer property stored in the QGIS project (never in the output data), so clicking them opens the right file. For other layers — for example a GeoPackage loaded later — the viewer uses the file already open in the dock, or asks for it once and remembers it for that layer. Map positions come from the clicked feature's own geometry and its `sta_start`/`station_start`, `sta_end`/`station_end` or `length` attributes, so the marker follows whatever coordinate interpretation produced the layer.

## Interactive Station & Offset Locator

Open **Plugins → LandXML Road & Terrain → Station & Offset Locator**. In the dock, open the imported LandXML file, select an alignment, and explicitly select the same **Coordinate interpretation (OpenRoads: usually Swap X / Y)**, **Output CRS**, and any shift, rotation, scale or source CRS used to import it. Settings are not inferred from layer geometry or the map CRS. Check a known control point first. The existing stored, swap, offset, swap + offset, Helmert and reprojection choices are supported.

Press **Click map** and click anywhere to display the nearest station and signed perpendicular offset: **negative = left, positive = right**, looking in the direction of increasing station. The station field and result always use **engineering notation with three decimal places** for declared source units, after both map clicks and manual lookup. Clicked offsets also show three decimals; map markers retain calculation precision. A red circle marks the corresponding point on the alignment; a blue cross marks the station/offset position. Beyond an endpoint the station is clamped; the displayed nearest distance includes the distance beyond the endpoint, while the offset remains perpendicular. Enter a station as a **number or engineering notation** (`803+19.359` = `80319.359` in feet; `1+025.359` = `1025.359` in metric source units) and a signed offset, then press **Locate station / offset** to highlight and centre that position. Numeric station input is reformatted to engineering notation after lookup. Negative station notation such as `-1+025.359` applies the minus sign to the whole station. Engineering input requires declared horizontal units; undeclared units keep numeric station input and display. Closing the dock stops picking and removes its highlights; another map tool also stops picking.

Stations and offsets remain in the declared source horizontal units, including feet and US survey feet. Helmert scaling changes map geometry, not station/offset units. Reprojection performs lookup in the projected source CRS, then transforms markers to the map CRS; it does not measure distances in map degrees. The existing CRS/unit consistency checks apply. Unknown units are labelled as undeclared; no vertical datum or elevation is inferred or changed.

Tangents, circular curves and declared clothoid spirals reuse `landxml/stationing.py` with true source distances, avoiding accumulated chord-length station error. Positions and tangent directions are interpolated on sampled geometry: **Maximum curve segment** defaults to **0.1 source units** and can be reduced for tighter curves or larger offsets. This is a sampled locator, not an analytic curve solver. Missing start stations, invalid station equations, duplicate alignment names, disconnected geometry and unsupported spiral types are reported rather than assigned guessed stationing. The dock is available in QGIS 3.44 and QGIS 4 and can be moved or floated.

### Station equations

Declared roadway `StaEquation` records support multiple ahead/back jumps with increasing station progression. The locator accepts engineering station input and offers **Station region (equations)** to resolve repeated stations; Automatic succeeds only when there is one physical position. A station inside a forward-jump gap does not exist. Map clicks show the engineering station, region, internal station and distance along. At an equation point both back and ahead labels are shown; the ahead region is the default. Offset signs follow alignment travel direction.

Metric notation uses `1+950.000`; feet use `19+50.000`. Units stay as declared, with international feet and US survey feet distinct. At internal station 2000, an equation back 2000 = ahead 1900 makes engineering station 1950 occur at internal 1950 (R1) and 2050 (R2). Equations change labels, not coordinates or road length.

Existing numeric station fields, profile/section source stations, station-point intervals, sampling, quantity integration, exclusion ranges and design-speed ranges retain **continuous internal station** (alignment start + distance). Station-point exports always add `engineering_station`, `station_region` (1-based, 1 without equations), and `distance_along`; their `station_label` applies equations and includes the region. Complete Road Design adds a non-spatial `station_equations` table. Other existing layer station labels remain internal. HTML reports include the equation table and station-basis note; profile chart exports identify internal stations, and section drawings show engineering region plus internal station. Profile Viewer CSV exports preserve existing columns and append engineering station, label, region and distance for station columns. Prepared and recommended-profile LandXML retain source equations and internal geometry stations.

Malformed/nonfinite, out-of-range, unordered, duplicate-position and inconsistent-back equations are reported by inspection as `station_equation_error` and a warning. Independent terrain exports and surface cut/fill remain usable. Station-dependent tools reject the invalid equation set with a clear error; Complete Road Design rejects the package before creating outputs. Missing `staBack` is derived from the preceding region; missing `staIncrement` means increasing. Explicit decreasing progression is currently rejected. Specialized railway posting conventions and manually authored equation editing are outside this feature.

See [station-equation interpretation and validation](docs/station-equations.md) for Civil 3D/OpenRoads evidence and limits. The shared parser uses declared attributes and namespaces, without vendor-name-based coordinate or station shifts. Verify nonstandard exports against source-software reports before engineering use.

## Earthworks and quantities

All three tools have a **Volume units** selector: **Automatic (default)**, **Cubic yards (CY)**, **Cubic feet (CF)**, or **Cubic metres (m³)**. Automatic exports CY for foot-based projects and m³ for metric projects; an explicit choice converts volumes to that unit regardless of the input unit system. Reports label cut, fill, net, material volumes and mass-haul ordinates explicitly; interval and footprint tables include a `volume_unit` column, and corridor/surface Processing results include `VOLUME_UNIT`. Numeric volume field names stay unchanged, but their values follow the selected output unit. Regenerate old reports and tables to apply this change.

Lengths, depths, section areas, slope areas and depth rasters retain their coordinate units (ft/ftUS and squared feet, or metric units and their squares). US survey feet use the exact 1200/3937 metre definition; CY uses the international yard (0.9144 m) and CF uses the international foot (0.3048 m). For Surface Cut/Fill, Automatic uses the output CRS horizontal unit to select CY or m³, and conversion accounts separately for source elevation units. Civil 3D recorded volumes are converted from their declared `volumeUnit` into the selected output unit before comparison, never treated as cubic coordinate units; comparison is omitted if that declaration is missing or unsupported.

Volume calculations require known horizontal and vertical units. Use **Prepare LandXML** to explicitly supply missing units; profile/section quantities also require matching horizontal and vertical units. A profile comparison without a volume estimate can still run with undeclared elevation units. These tools are design aids, not a substitute for the design software's own quantity reports.

**Profile Cut/Fill Analysis (Existing vs Design)** compares the design profile with the existing-ground profile along each alignment. Depth = design − ground (positive fill, negative cut). Every source breakpoint is kept and zero crossings are inserted exactly. Outputs: a station table at any interval; cut/fill segments with length, maximum and mean depth and *high fill*/*deep cut* flags (default 3 m); cut↔fill transition points on the map; and an HTML report with the long-section and a depth diagram. A positive **formation width** adds a *level-section estimate* — area h·(W + s·h) with your fill and cut slopes, side-slope length h·√(1+s²) per side — for early-stage quantities when no corridor sections exist. It ignores ground cross-fall, pavement depth and ditches.

**Corridor Section Quantities** uses station-relative `CrossSect` records, as exported from Civil 3D sample lines:

- *Cut and fill* areas between the existing-ground and design section lines, average-end-area volumes, and a mass-haul ordinate with an optional cut-to-fill (shrink/bulk) factor. With **Use Datum** (default), earthworks are measured to the exported `Datum` links (bottom of pavement) and the design surface outside them.
- *Materials:* volumes of every closed corridor shape (for example pavement, base and subbase layers), using the shape area Civil 3D wrote.
- *Side slopes for grassing:* sloped surface areas between the formation hinge (outer edge of the corridor shapes) and the daylight point, measured on the finished design surface and split into embankment (fill) and cut slopes. Segments flatter than 1:10 (shoulders, ditch inverts, berms) are excluded, and slopes steeper than 1:1.5 are reported separately as needing stabilisation beyond grassing. Both ratios are parameters.
- *Map layers:* side-slope band polygons per interval and side (attributes: fill, cut and steep slope area, plan area) and an earthworks footprint between daylight lines, styled cut/fill/mixed.

Section surfaces are identified from source evidence when the names are left blank: existing ground is the section surface named inside an existing-ground `ProfSurf`, and the design surface matches a `Roadway@surfaceRefs` corridor surface. If either cannot be identified, the tool says so and you enter the name; material quantities are still reported. Sections farther apart than the maximum spacing (default 100) and excluded station ranges are not integrated, and the report lists what was skipped. No curvature correction is applied.

**Cross-Section Sheets and Report** plots corridor sections as multi-page PDF sheets (A4, A3 or A1; 1–12 sections per sheet) with a title block and legend, an optional HTML report (a table of every section plus drawings) and one PNG per section. Each drawing shows ground and design lines, shaded cut and fill, pavement layers from the corridor shapes, the Datum, side-slope ratios (red when steeper than the stabilisation threshold), daylight offsets, centreline FRL and EG levels, and cut/fill areas. Each section fits its own width at the chosen vertical exaggeration (default 2) unless a fixed half-width is set. A station range and interval select, for example, every 50 m between 10000 and 12000.

**Surface Cut/Fill (TIN Difference)** grids two TINs on a shared raster and writes compare − base as a GeoTIFF (styled cut-orange/fill-green), with cut, fill and net volumes and areas. Triangles hidden by a surface boundary are excluded. When the LandXML contains a Civil 3D `SurfVolume` for the same pair, its recorded volumes are printed and tabulated beside the grid result.

## Corridor design: plan, profile and section editors

The **Plan Editor** dock draws a horizontal alignment on the map: click to add PIs, drag them, drag a curve's handle to change its radius, and type radii and spiral lengths in the table. Each change refits at once; a change that cannot be fitted is refused with the reason and the design stays as it was. It starts from a line feature, a Civil 3D or OpenRoads alignment, or a feature line or breakline (whose levels become the design profile), checks radii, transitions and tangents against the chosen criteria (advisory), and saves LandXML in the axis order you choose. Click a curve to select it; right-click a PI, curve or leg to edit the curve (with the standard's minimum radius), insert or delete a PI. The **Profile Viewer** designs the vertical profile: an optimised first design from the ground (grades within the limit, dips passed over, control levels met, curves from the standard's K), then click a PVI or curve to edit it, right-click the line to add a PVI or curve, with advisories for climbing and descending lanes, escape ramps, high fills and deep cuts. The **Corridor Section Editor** designs the cross-section. Each editor ends with a button to the next step (plan → profile → sections → reports and 3D).

The Section Editor shows the live section at a station on the real ground (a TIN in the file, a surface in another LandXML, or a DEM): lanes, shoulders, kerbs and channels, footways, cycle tracks, verges, side drains, medians, barriers, custom shapes and the daylight (slopes by height, benches, retaining walls in cut or fill, toe and cut-off drains). Drag widths and crossfalls, click any point to see why it is there, and assign assemblies to station regions with transitions. Superelevation comes from the file or is computed from the standard (runoff over the spiral or from the tables, relative gradient, rotation about the centreline or an edge); curve widening comes from the standard's table. **Features** (bus bays, truck lay-bys, brake check areas, climbing and descending lanes, auxiliary and ghost-island lanes, junction mouths and accesses, truck escape ramps) build themselves into the sections by chainage.

Section standards are data files (Kenya RDM 1.3, AASHTO 2018 metric and US customary, Generic): templates, build-ups, drain types, slope tables and advisory limits with their clauses. Nothing is locked to a standard; departures are listed and the corridor builds as designed. **Save as standard** writes your own.

**Build** writes a LandXML with cross-sections, finished and datum TINs and coded feature lines, an HTML report, and quantities (average end area, the same as Corridor Section Quantities: cut and fill, topsoil, unsuitable, every course, kerbs, drains, barriers, walls, culverts) with an Excel bill of quantities from your item list and rates. A variant project adds a side-by-side comparison. **Export stage** writes the concept for Civil 3D (feature lines with three-point arcs) or OpenRoads Designer (breaklines) as the alignment only, with profiles, with surfaces and feature lines, or complete.

## Grading Editor and the Workflow panel

The **Grading Editor** draws pads and graded lines (ramps, haul roads, bunds, swales) on the map with a level at every vertex, like Civil 3D feature lines: a pad can be level, fall one way or be twisted; a line has a top width and crossfall. Batters (optionally benched) run to the ground from the nearest edge level, and the cut, fill, daylight line and totals update after every edit, with a vertex table showing the ground and the cut or fill at each vertex and level tools (all at a level, raise, ground + offset, grade along). **Build** writes a LandXML for Civil 3D (ground and design TINs on one adaptive mesh, outlines with their vertex levels, daylight lines), the design GeoTIFF, a DXF and a quantities report. Design Surface from Shapes takes the same pads and lines from PolygonZ and LineStringZ layers.

The **Workflow** panel lists the road steps (ground, plan, profile, sections and corridor, reports and 3D, export to Civil 3D, OpenRoads, DXF or the Road Furniture Designer) and the site steps, each opening the right tool on the result of the step before. Large panels dock at the bottom and can **Pop out** into their own window for a second display. The editors design in a projected design CRS (declared by the file when it fits, the project's, or chosen; never guessed) and draw over a map in any CRS; DEMs in another CRS, such as FABDEM in EPSG:4326, are resampled into it.

## Site grading (land development)

The site-grading tools have their own toolbox group, **8. Site grading (land development)**, apart from the road-corridor earthworks. They work on surfaces (volume, design, existing-ground, pond), not alignments, and need no corridor. Each has a **Vertical unit** choice for files that do not declare it (Civil 3D metric exports usually omit it): the unit comes from the file or from this explicit choice, never by inference, and a choice that contradicts a declared unit is an error.

**Design Surface from Shapes (Platforms, Basins, Pits, Stockpiles, Terraces)** draws a design surface from polygons on a DEM or a LandXML TIN: platforms with cut and fill batters, ponds and basins, open and borrow pits with benches and berms, stockpiles, mounds and bunds (to a top level or a volume), terraces, and golf fairways, greens and bunkers. Polygon attributes (`shape`, `level`, `floor`, `top`, `volume`, slopes…) override the defaults, shapes apply in `order`, and the output LandXML (existing ground, design, outlines and daylight lines) goes straight into the tools below, with a design GeoTIFF and an HTML volume report.

**Grading Quantities (Volume Surface)** computes exact cut, fill and net volumes from a volume (depth) surface such as a Civil 3D TIN volume surface. Each triangle is integrated as a linear prism and split exactly at zero depth, so no grid is used. It reports plan, cut, fill and at-grade areas, maximum depths and the exact plan area in each depth band, as an HTML report and an optional CSV. Volumes are in place, with no shrinkage or bulking factors. Enter the Civil 3D cut/fill summary (factor 1.0) to reconcile: each value is checked against a tolerance (default 0.01) and the run reports PASS or FAIL. On two private industrial-site exports the results matched the Civil 3D summaries within 0.005 m³, the rounding of the Civil 3D tables. Leave the surface blank only when the file identifies exactly one volume surface. Civil 3D metric exports often omit the vertical unit: choose it with **Vertical unit** (it is never inferred), or declare it with Prepare LandXML.

**Without a volume surface** (OpenRoads, or a Civil 3D file exported without one), enter the design surface and an **existing-ground surface**. Grading Quantities, Earthwork Balance (sites written as `Design | Existing`) and Grading Revision Comparison (an existing-ground surface per revision) then build the exact depth surface themselves: every design triangle is clipped against the existing triangles it overlaps, and on each piece both surfaces are linear, so the volumes are those of a TIN volume surface built from the same two surfaces. Only the area both surfaces cover is counted; design area outside the existing ground is reported. On a private site the result equalled the Civil 3D volume surface within 0.001 m³ (1.2 million existing-ground triangles, under 10 s).

**Platform Levels and Falls** reads a design (finished-level) surface. Each triangle is classed as flat (below the flat threshold, default 2 %), sloping (up to 30 %), batter (30–250 %) or near-vertical, and flat triangles that share an edge form a platform. Each platform polygon carries its area, mean, minimum and maximum level, overall fall and the bearing it falls towards (area-weighted plane fit), mean local grade and the share of its area flatter than the minimum fall. Platforms whose overall fall is below the minimum (default 0.5 %) are flagged, because water can pond on them. The HTML report adds the area in each slope class.

**Basin Stage–Storage** builds the stage–storage table of a pond or basin surface: storage and water area at each level from the floor to the rim, integrated exactly over the triangles. Leave the rim blank to use the spill level (the lowest point on the surface edge). With a required volume, capacity is checked with freeboard (default 0.5) and reported as PASS, PASS TO RIM ONLY, FAIL or NOT CHECKED. A **basin area** polygon limits it to one pond when the surface covers a whole site.

**Earthwork Balance (Volume Surfaces)** balances cut and fill across one or more volume surfaces, one per site, for each shrinkage factor (default 0.85, 0.90 and 0.95, compacted per in-place). Each site uses its own cut first; surplus then supplies the other sites, and what remains is import or spoil. An unsuitable share of cut and topsoil stripping can be entered; both are reported separately. The balance assumes surplus can be hauled between the listed sites.

**Grading Revision Comparison (Volume Surfaces)** compares two grading revisions through their volume surfaces, from one or two LandXML files: cut and fill of each, and the change, overall and by zone if you supply a zone polygon layer. An optional raster maps the depth change. Compare the existing-ground surfaces separately before attributing a change to the design.

**Grading Edge Analysis (Walls and Batters)** schedules the edges of a graded site from its design and existing-ground surfaces: retained edges (walls, or where a batter is missing) and batters around the earthworks footprint, by height band and cut or fill, and the walls and batters between platforms inside it. The footprint edge is walked triangle by triangle on the design TIN, so lengths are true plan lengths and no grid is used. Outputs are 3D edge lines, internal-step polygons, an HTML report and a CSV schedule.

**Surface styles.** Surfaces can be coloured by elevation, slope (%), cut/fill depth or aspect, with preset or custom class breaks and colours, written as short text such as `slope`, `depth: -2, 0, 2`, `elevation: equal 9 | terrain` or `plain #cfd8c4`. **Surface Classes** writes the classes as styled polygons with their areas (elevation and depth bands are cut exactly inside each triangle). The same style text drives the maps of the **Site Grading Report** (one HTML page with cut and fill, styled plan maps with the daylight line and platform labels, platforms, the edge schedule and internal steps) and the meshes of **Export 3D Scene**.

**Export 3D Scene and Viewer (Site Grading)** writes `scene.json`, binary PLY meshes and an offline `viewer.html` (the plugin's own WebGL viewer, with platform labels as callouts): the design and the surrounding existing ground coloured by their styles, daylight lines, platform outlines, retained edges and batters, road centrelines at profile level (conceptual, not cut into the terrain), labels and camera views, in the output CRS relative to a scene origin. `tools/render_scene.py` renders a scene with PyVista; the format is described in `landxml/scene.py` and the user guide.

**Export 3D Scene and Viewer (Roads and Terrain)** (Reports and sheets) renders any area in 3D for road or site work: LandXML surfaces each with its own style (`EG = plain #cfd8c4; FG = depth over EG`), DEM rasters (GeoTIFF or any GDAL raster, thinned to a triangle budget), contours per surface with index contours, alignments (3D at profile level where a profile covers them, otherwise draped) with station labels, LandXML feature lines and breaklines, and any QGIS line or polygon layers (their own Z or draped). The scene area is a map extent, a polygon layer, or an alignment with a surrounding terrain width (0 = Auto) between two stations, which also gets side and along-the-road views; it only limits what is shown. Tick **Generate a feasibility road** to build a concept road on an alignment's profile (side slopes to the ground, bridges, a culvert and pier schedule, context roads that follow the ground); without an area the scene is then a strip along the roads. Already have a proposed terrain? Add it as a surface instead. Every scene export, including the site-grading one, writes **`viewer.html`**: a self-contained interactive viewer built into the plugin (plain WebGL, no libraries, no internet) that opens in any current browser. Rotate, pan and zoom; switch layers and set their opacity; change the vertical exaggeration; click a surface to read its coordinates, level and cut or fill; jump to the saved views or copy the current one back into the tool; and save a PNG at up to 3 × screen size with the legend and compass beside the model. Labels are drawn as callouts with leaders beside the model so they do not cover it.

**Finished designs.** Leave the surfaces empty for a corridor already designed: the ground is drawn as ground and the finished surface as the road, painted with the design's own carriageway and shoulder edges (from its coded feature lines, or the flat formation of the surface), so nothing needs re-entering. Generated bridges and culverts are marked proposed and can be hidden with one switch.

**Design review in the viewer.** Reviewers comment straight on the 3D model: pins and road stretches carrying the station, level, category, priority, status, the view and an optional sketch, with reply threads. Comments autosave in the browser; **Save reviewed copy** sends them back inside the HTML, and **Merge…** combines several reviewers. The wheel zooms to the cursor, double-click sets the orbit point, a section cut steps along the road and a measure tool reads distances and grades. In QGIS, **Load Review Comments (3D Viewer)** turns reviewed copies into 3D point and line layers with a CSV register, and **Answer Review Comments (3D Viewer)** writes the designer's replies back into the page.

## Road Design Report

**Road Design Report** writes one HTML page per file, with a section for each alignment:

- Summary cards: length, chainage, curves and spirals, minimum radius, maximum grade, minimum crest and sag K, design speed (from Civil 3D speed stations or Roadway speeds) and maximum superelevation.
- A schematic plan with lines, curves and spirals in different colours, chainage ticks, start and end marks, a north arrow and a scale bar. Choose whether the file stores northing first (Civil 3D) or easting first. The plan is not georeferenced.
- Curvature diagram (1000/R, right +, left −) with radius labels and spiral bands.
- Gradient diagram with grade labels and crest/sag vertical curve bands.
- Long-section against existing ground with a cut/fill depth diagram.
- Superelevation diagram of left and right lane cross-slopes, built from the transition stations and full rates in the file. LandXML does not store the normal crown rate, so it is an input (default 2.5%).
- Tables of horizontal elements (length, radius, spiral radii and A), vertical controls (grades, curve length, K) and superelevation transitions.

On long alignments, charts are split into strips (default 5,000 units per row). Print the page to PDF for a paginated report: each alignment starts on a new page and tables print in full.

## Geometric design review

**Geometric Design Review** checks the horizontal alignment, vertical profile and corridor sections in a LandXML file against a selectable standard. It only reviews what the designer controls in the geometric design (alignment, profile, superelevation and side slopes); pavement, drainage and structures are out of scope.

**Standards.** Three criteria files ship in `criteria/`:

- **Kenya RDM 1.3 (2025), Geometric Design of Highways, Rural and Urban Roads** (default). Values are taken from the manual's tables and referenced in every finding (for example Table 3.16 stopping sight distance, Table 6.1/6.4 K values, Table 5.1 minimum radii, Tables 5.9–5.11 superelevation, Chapter 7 phasing, Figure 12.4 and Table 12.6 barriers).
- **AASHTO Green Book 2018 (metric)**, the basis of Civil 3D's default design criteria. Stopping sight distance, K values and minimum radii follow the Green Book equations and tables; required superelevation is read from Tables 3-8, 3-9, 3-10 and 3-11 for e max 4%, 6%, 8% and 10%. AASHTO maximum grades depend on road class and are not tabulated in the file, so enter a **Maximum grade %** for grade checks. AASHTO run-out lengths for barriers are not included; the barrier warrant still runs.
- **AASHTO Green Book 2018 (US customary: ft, mph)** for LandXML declared in `foot`, `internationalFoot` or `usSurveyFoot`. Includes the US customary stopping sight distance (level and grades), crest/sag K, minimum radius, superelevation and one-lane runoff tables, checked against the 2018 Green Book (equations, and the printed Tables 3-8 to 3-10 for e max 4–8%) and Civil 3D's Imperial (2018) criteria. Supports 15–80 mph with e max 6%, 8% or 10%, and 15–60 mph with e max 4%. The 10% radius/rate thresholds use Table 3-11. Barrier thresholds and speed-step limits remain explicitly configurable advisory defaults.

Choose a **Custom criteria file** to use another standard: copy one of the JSON files and edit the tables. Criteria and LandXML must use the same unit family: metric with metres, US customary with feet. US survey feet and international feet are distinguished when comparing geometry with the criteria; explicitly mixed horizontal and vertical units are rejected.

**10% superelevation.** Select **10%** for e max in either review dialog with an AASHTO standard. Table 3-11 is bundled for US customary (15–80 mph) and metric (20–130 km/h), cross-checked with the Civil 3D 2027 AASHTO 2018 criteria files. Kenya RDM rejects this selection. Custom criteria can declare `supported_emax` (the default is `[4, 6, 8]`); a 10% standard must also provide its verified radius and superelevation tables.

**Feet/mph workflow.** Select **AASHTO Green Book 2018 (US customary: ft, mph)** in Geometric Design Review or the review section of Road Design Report. Enter speeds in mph and speed-range chainages in the file's feet, or leave speed at 0 to use the recorded speeds (the declared LandXML speed unit is respected). The maximum profile level change uses source length units: a value of 1 means 1 ft for a foot-based file. Findings and reports use ft, mph and ft/% for K; recommended profile text and LandXML preserve the source stations, elevations and foot type.

**Outputs.** A findings table and map points, an HTML report (summary, phasing diagram, banded long section with numbered findings, recommended PVIs, barrier schedule, findings), optional A3 **plan and profile sheets** (PDF, one sheet per window of *Sheet and long-section window length*, default 1,000 m), the recommended profile as Civil 3D text and as a comparison LandXML, and a changed-PVI CSV. Finding numbers match across the table (`finding_no`), report and sheets.

**Checks** (each finding has a code, severity, chainage range, the value found, the value required, the source table and a recommendation):

| Code | Check |
| --- | --- |
| V0–V2 | Missing vertical curve, crest/sag K below minimum, vertical curve too short (including the S7.3 small grade change rule) |
| G1–G4 | Grade above the absolute or desirable maximum, grade longer than the critical length, flat grade in cut |
| S1 | Stopping sight distance along the profile (line of sight from eye to object height on the sampled profile) |
| S2 | Sight distance on horizontal curves, using cut slopes beyond the daylight line from corridor sections |
| H0–H9 | Radius below minimum, missing or short transition spirals, short or long curves, broken-back curves, short and long tangents, isolated sharp curves |
| E1–E5 | Superelevation required, too low or above e max, run-off too short, combined grade too steep |
| P1–P7 | Alignment phasing: curve start hidden beyond a crest, crests or sags overlapping a horizontal curve, one-end overlaps, short crests inside sharp curves, horizontal curve changes near a sag, missing constant grade between crest and sag |
| D1–D3 | Design speed changes: steps above 20 km/h (10 km/h preferred) with the intermediate sections to add on the faster side, transition and oscillating speed sections shorter than 1 km, and curves sharper than the faster speed allows within 1 km of a speed reduction |
| R1 | Embankment height (hinge to existing ground at the toe) and side slope warranting a safety barrier, with run-out length and a barrier schedule by side |

**Design speed.** The review follows the design speeds recorded along each alignment, so a road whose speed changes with terrain is checked section by section. Define them in Civil 3D before exporting (**Alignment Properties → Design Criteria**, adding speed stations); the export writes them as `SpeedStation` features, and Roadway `DesignSpeed` records are also read. Where Civil 3D lists two speeds at one station, the later one applies. Each element (curve, vertical curve, straight) is checked at the highest speed over its length, so an element spanning a speed change meets the faster approach. The report lists the speed sections. Leave **Design speed** at 0 to use the file; a single speed, or **Design speed by chainage** such as `0-5000:60; 5000-:80`, overrides it, and the log says when file speeds are ignored. Terrain, road type and e max (4, 6 or 8%, plus 10% for AASHTO) select the table rows.

**Back to Civil 3D.** For each phasing, K and length finding the tool searches PVI moves and curve lengths (one end coincident, both ends coincident, or a clear separation) that satisfy K, overlap and grade limits, and picks the one that changes levels least. Fixes that change any level by more than **Apply profile fixes … at most (source length units)** (default 1 m or 1 ft) are reported but not applied. The recommended profile is written as:

- a text file for **Profiles → Create Profile from File** on the design alignment (station, elevation, curve length): use this to apply the fixes;
- a comparison LandXML with a copy of the alignment named `… (review)` carrying both the design and the recommended profiles. Civil 3D's LandXML import always creates a new alignment, so use this file to compare; apply fixes to the design alignment with the text file;
- a CSV of the PVIs whose station, level or curve length changed.

The HTML report has summary cards, findings by category, a two-lane phasing diagram (horizontal over vertical curves), the change in elevation along the route, a table of recommended PVIs, a barrier schedule and the findings table. The findings are also written as a table and as points on the alignment.

**Road Design Report** runs the same review when a standard is selected and adds it to each alignment's section.

Limits: Figure 12.4 of RDM 1.3 is a chart; only its stated example (6 m height with slopes steeper than 1:3) is encoded, with a judgement band between 1:3 and 1:4 and from 3 m height. Sight distance on curves needs corridor sections; without them only the profile sight distance is checked. Intersection, passing and decision sight distances are not checked. Recommendations are a starting point for the designer, not a substitute for design judgement or a Departure from Standards process.

## Coordinate and unit handling

LandXML numeric coordinates are kept in stored order. The plugin does not infer X/Y order, datum, false easting/northing, offset, CRS, or elevations. The user must choose an output CRS. Swap, offset, 2-D Helmert and reprojection are available only as explicit Processing choices. Reprojection also requires an explicitly chosen source CRS. A LandXML CRS declaration is shown for reference and is never applied automatically.

**OpenRoads/Civil 3D axis order.** Standard LandXML plan coordinates are Northing, Easting (Y, X), with elevation third; see the [ICSM LandXML mapping](https://www.anzlic.gov.au/sites/default/files/files/ePlan-Protocol-LandXML-Mapping-v2.1.4.pdf) and [Civil 3D documentation](https://help.autodesk.com/cloudhelp/2022/ENU/Civil3D-UserGuide/files/GUID-4D10ABA5-5EA0-41A8-BB61-C3F446CE7C6B.htm). The downloaded FHWA OpenRoads examples follow this convention. Choose **Swap X / Y** to obtain GIS X = Easting, Y = Northing. Every coordinate-interpretation selector includes this guidance and detailed help. Verify a known control point: edited or nonstandard files may already contain Easting, Northing and should use **Use stored coordinates**. Apply the same interpretation to matching geometry and terrains. Preparation preserves stored order. Axis swapping does not establish a CRS, convert units, or change profile station/elevation or section offset/elevation pairs. This convention is not a guarantee for every OpenRoads version or modified export.

`USSurveyFoot`, international `foot` and `meter` are distinct. If LandXML declares one of these units, the selected CRS used to interpret stored coordinates must have matching horizontal units; otherwise Processing stops. Reprojection uses the selected source and output CRSs. The plugin does not infer a missing vertical unit or convert elevations. A source CRS and axis order must be verified against project metadata and control before design use.

## Supported entities and limits

- TIN points and triangular faces (faces flagged invisible with `i="1"`, which Civil 3D writes for triangles hidden by a surface boundary, are excluded from rasters, boundaries and volumes), multiple surfaces, TIN edge boundaries, breakline and feature-line `PntList3D`/`PntList2D` geometry, and `PlanFeatures` (how Civil 3D exports feature lines) read as feature lines from their `CoordGeom`, including Civil 3D's three-point feature-line curves and its elevation points between PIs.
- Horizontal `Line`, circular `Curve`, and **explicitly declared clothoid** `Spiral`; compound geometry is kept as connected segments. Unsupported or disconnected geometry is reported rather than joined into a false line.
- `PVI` and `ParaCurve` vertical controls, tangent grades, crest/sag classification and sampled profile graph lines.
- Cross-sections: absolute `PntList3D` lists keep their coordinates. Station-relative `CrossSectSurf` offset/elevation lists (Civil 3D sample-line exports) are positioned along their own alignment as 3D lines, one per surface; earlier versions read these offset/elevation pairs as map X/Y. Corridor links and shapes (`DesignCrossSectSurf`) feed Corridor Section Quantities.
- Existing-ground and other surface profiles (`ProfSurf`), including gaps where the surface does not cover the alignment; nothing is interpolated across a gap.
- Stationing uses true arc length along curves and spirals for station points, 3D centerlines, map profiles and station/offset placement.
- 3D centerlines use the station range covered by a matching vertical profile. When a profile covers only part of an alignment, the covered segment is exported and the omitted range is reported; missing Z values are not filled with zero.
- Alignment station points follow whole multiples of the requested interval (for example, 20, 40, 60) even when the alignment starts at a fractional station. The individual tool can optionally add an off-interval alignment endpoint; this is off by default. Complete Road Design exports interval points only.

Current limits: the design review encodes only the tables listed above; the superelevation diagram assumes the usual two-lane rotation about the centreline; earthworks volumes use average end areas without curvature correction; superelevation, pipe networks, COGO points and plan features are not imported yet; circular vertical curves and non-clothoid spirals are reported as unsupported; decreasing station progression and semantic terrain void/hole classification are not implemented; 2D and 3D line records must be exported separately through individual Processing tools. OpenRoads road behavior beyond the one private alignment/profile export, including corridors, needs further validation. The preparation tool writes combined LandXML from source exports; exporting arbitrary QGIS layers to LandXML is not supported. GeoPackage, GeoTIFF and 3D vector output are supported; no DGN writer is attempted.

## Install the development plugin

In QGIS, choose **Settings → User Profiles → Open Active Profile Folder**. Inside that folder, open `python/plugins` (create those directories if needed) and place this repository checkout there as a directory named `landxml_tin_to_geotiff` (the plugin's permanent folder name; a different name installs a second copy). A symbolic link to a checkout elsewhere also works. Restart QGIS, enable **LandXML Road & Terrain GIS Tools** in **Plugins → Manage and Install Plugins → Installed**, then search the **Processing Toolbox** for **Inspect LandXML**. QGIS supplies NumPy and GDAL/OGR; this plugin has no separately installed Python dependency.

### Package a ZIP for testing or release

From the repository root:

```
python -m pip install bandit detect-secrets flake8
python tools/build_release.py
```

The build script runs these tools through the same Python interpreter, so their executable launchers do not need to be on `PATH`. On Windows, pip's warning that its Scripts folder is not on `PATH` can be ignored for this workflow.

This writes `dist/landxml_tin_to_geotiff-<version>.zip` from the working tree, including tracked and non-ignored untracked runtime files (tests and developer documents are left out), and runs the checks plugins.qgis.org applies on upload: the package layout, forbidden and hidden files, required metadata, LICENSE, executable permissions, Bandit with the repository's enabled rules, detect-secrets and flake8. Review the ZIP contents before publishing. In QGIS, choose **Plugins → Manage and Install Plugins → Install from ZIP**, select the ZIP, and enable **LandXML Road & Terrain GIS Tools**. Search the **Processing Toolbox** for **Inspect LandXML** to confirm it loaded.

## Test and manual check

Run the parser and headless QGIS Processing suite from an environment with QGIS Python bindings and GDAL/OGR available:

```sh
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t . -v
```

`tests/test_landxml.py` and `tests/test_earthworks.py` need only Python and NumPy (plus GDAL for `core.py`). `tests/test_qgis_processing.py`, `tests/test_prepare.py`, `tests/test_gui.py` and `tests/test_station_locator.py` need the QGIS bindings; the GUI tests run headless with the `offscreen` Qt platform. Locator tests cover map clicks, manual lookup, coordinate operations, metre/US survey foot values, map reprojection, invalid inputs and tool cleanup; earthworks tests independently check circular-curve and clothoid positions and stationing. Preparation tests cover split and complete exports, unit/CRS conflicts, coverage holes, repeated runs, atomic writes and downstream reports. The synthetic corridor fixture is a level-section template whose areas, volumes and slope lengths have closed-form answers.

Some QGIS distributions require their bundled Python executable and environment variables. See [the compatibility audit](docs/qgis4-audit.md) for the tested runtime and coverage.

GitHub Actions runs this full suite in official QGIS 3.44.15, 4.2.3 and 4.4.0 containers on pull requests and pushes to `main`, including Processing, preparation, GUI, project settings, styles and station/offset locator tests. The separate parser/earthworks and Bandit checks also run. Headless tests do not replace the desktop checks below or verification against survey control.

Manual check in QGIS 4.2.2:

The committed fixtures use synthetic coordinates. Any CRS selected for these checks tests Processing unit behavior only and does not establish a real-world location.

1. Run **Inspect LandXML** on `tests/fixtures/openroads/terrain_minimal.xml`; confirm OpenRoads Designer, `USSurveyFoot`, one TIN surface, one breakline, and warnings for missing CRS/vertical unit.
2. Run **Extract LandXML Breaklines** with **Use stored coordinates** and an explicitly selected ftUS CRS for the synthetic fixture. Confirm one 3D line and `feature_code=Breakline`, `surface_name=Synthetic terrain`, `source_user_id=42`.
3. Run **LandXML TIN to GeoTIFF** on the same fixture at pixel size 1; inspect its CRS, extent, NoData and elevation range. Repeat with a deliberately mismatched meter CRS and confirm Processing rejects the unit mismatch.
4. Run alignment, profile and cross-section tools on `tests/fixtures/civil3d/road_minimal.xml` with a meter CRS such as EPSG:26915 for map outputs. For **Extract LandXML Profiles**, select the graph and control outputs and use vertical exaggeration 4: the graph ends at plotted Y 8 while its source elevation is 2; the control layer has five points including VPC, VPI and VPT, and the curve VPI has K 3.75. The profile graph has no map CRS. Optionally select both map profile outputs, set **Map profile offset** to 25, and choose EPSG:26915; the schematic profile should appear beside the synthetic alignment near X 0–28, Y 0–10, with points outside its station range clipped. Check the line/curve/clothoid chain and section Z values separately.
5. Run **Profile Cut/Fill Analysis** on `tests/fixtures/civil3d/corridor_synthetic.xml` with a meter CRS (for example EPSG:32637), segment and transition outputs and a report. Expect fill from 0+000 to 0+100, cut to 0+200, one fill→cut transition at 0+100 and maximum depths of 1.00.
6. Run **Corridor Section Quantities** on the same fixture with **Use Datum** off: cut and fill 575, embankment and cut slope areas 223.61 each, Pave 200 and Base 400. Load the side-slope layer; the 0+000–0+050 left band has plan area 75.
7. Open the **LandXML Profile Viewer**, load the extracted alignment layer, press **Pick Alignment Profile on Map** and click the line: the long-section opens at the clicked chainage, hover moves the map marker, and **Export** writes PNG/SVG/PDF/CSV/HTML.
8. On a copy of an actual project export, run **Inspect** first, choose source/output CRSs and any explicit coordinate operation, then compare source and output bounds with known control. Do not assign a CRS solely from coordinate magnitudes.

Only synthetic LandXML fixtures are committed. Private project exports should remain outside Git.

## History and license

See [CHANGELOG.md](CHANGELOG.md) and [HISTORY.md](HISTORY.md). Original work and attribution: [EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools](https://github.com/EdmondAkello/LandXML-Road-and-Terrain-GIS-Tools). Copyright (C) 2026 Edmond Akello. GPL-2.0-or-later (version 2 or, at your option, any later version); see [LICENSE](LICENSE).

## Citation

If you use the plugin in your work, please cite it through its Zenodo record: Akello, E. and Winstead, C. LandXML Road & Terrain GIS Tools. Zenodo. https://doi.org/10.5281/zenodo.23402501 (all versions). Version-specific DOIs and a citation in other formats are on the record page and in `CITATION.cff`.
