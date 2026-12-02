# Handoff notes

## Recommender metrics (FROZEN)

**The recommender is FROZEN as of row 4** (2026-11-29): cosine ranking,
range-filtered request suggestions, level-3 salinity hard filter, species
data and soil classes as committed. Change it only with a new row here.

Source A ground truth (reference tolerance ranges). Run
`python -m scripts.tools.eval_split` for the full K = 1, 3, 5 tables.

Rows use different labels; compare lift over random, not raw P@K.

"Random P@K" = expected precision of a random ranking under that row's
label = mean fraction of relevant species per barangay (the same for
every K). Lift = P@5 / random P@K. Rows 1-3 were recomputed from the
species data and soil/salinity maps in git (commits a2c598d and
541a018) with each row's label rule; row 4 from the live database
(the same method on the committed files gives the same value).

Eastern Pangasinan (Districts 5 and 6, 478 barangays):

| # | Version | P@1 | P@5 | NDCG@5 | Random P@K | Lift (P@5) |
|---|---|---|---|---|---|---|
| 1 | Defense (old salinity label, old species data) | 0.5690 | 0.5234 | 0.5351 | 0.3246 | 1.61 |
| 2 | Fixed salinity label, OLD species data | 0.6715 | 0.5841 | 0.6044 | 0.3484 | 1.68 |
| 3 | Fixed salinity label, NEW species data | not recorded | 0.5444 | 0.5533 | 0.3922 | 1.39 |
| 4 | EcoCrop soil classes (28 species) | 0.7929 | 0.6126 | 0.6488 | 0.5226 | 1.17 |

The label fix (row 1 to row 2) only corrects how relevance is judged; the effect of the new species data is row 2 to row 3.

Drop explained by midpoint cosine vs wide absolute ranges; range-based ranking rejected as circular with the range-based label. Future work: Gower + CENRO field validation.

All 1,199 barangays with ground truth:

| # | Version | P@1 | P@5 | NDCG@5 | Random P@K | Lift (P@5) |
|---|---|---|---|---|---|---|
| 1 | Defense | 0.5863 | 0.4857 | 0.5104 | 0.3327 | 1.46 |
| 2 | Fixed label, OLD data | 0.6580 | 0.5556 | 0.5809 | 0.3525 | 1.58 |
| 3 | Fixed label, NEW data | not recorded | 0.5134 | 0.5338 | 0.3993 | 1.29 |
| 4 | EcoCrop soil classes | 0.7123 | 0.5705 | 0.6001 | 0.5297 | 1.08 |

Baseline coverage per species:
`docs/coverage_baseline_fixed_label_old_data.csv`. After re-seed:
`docs/appendix_species_coverage.csv`.

## Limitations

- Soil classes: the 28 FAO EcoCrop species use EcoCrop's absolute soil
  texture; the 30 compiled species keep researcher-assigned (narrower)
  soil classes, so they are filtered out more often than verified
  species. Soil was the main cause of range failures (13,344 of 16,852
  failing species-barangay pairs before this change).
- Banaba (45/478) and Molave (0/478): their source ranges exclude local
  planting areas. CENRO to validate.
- Salinity in the cosine ranking still treats tolerance as preference
  (a salt-tolerant species scores as if it wanted salt). Future work.

## Module 8 cleanup

- **Inactive duplicate species rows.** Older `tree_specie` rows with
  `is_reference = false` that share a scientific name with an active row:
  Pinus kesiya, Annona muricata, Gmelina arborea, Syzygium cumini,
  Annona squamosa. Also the inactive row `tree_id 7` "Eucalyptus"
  (Eucalyptus spp. grandis/tereticornis).
  Delete each one only if nothing references it
  (`reforestation_record.tree_id`, `species_category.species_id`).
  On 2026-11-28 none of them had references. Re-check before deleting.

## Organizations recorded twice

- The contract files spelled 9 organizations in two ways ("X, Inc." and
  "X,Inc."), which made 18 rows. `python -m scripts.tools.merge_organizations`
  merges the 9 pairs (12 sites move); it is a dry run until `--apply`. Run it
  once on every database that had the import. The audit log
  (`merge_organization`) keeps each old name, old ID and the moved sites.
- The import now reuses an organization whose name differs only in
  punctuation, spacing, capitals or "Inc.", so it makes no new pairs.
- **Never re-import the contract file on a database that already has it
  (adds duplicate planting records).**

## Planting records added twice

- A contract with no date used to get the day of the import as its planting
  date, so importing the file again added the record again. The import now
  stores no date and sets `date_planted_unknown` (migration `d2a7e4c9b1f6`),
  and finds the earlier record by site, species and quantities.
- On a database imported before that, run
  `python -m scripts.tools.remove_duplicate_plantings` once. It is a dry run
  until `--apply`. The audit log (`delete_duplicate_planting`) keeps every
  deleted row's values.
- A near-duplicate (the same planting, but one row lacks a value) is listed
  with the command that merges it: `--merge KEEP REMOVE`, by record ID. The
  contract data has one, at site code `23-015546-0004-0050` (Alibeng).
- Rows imported before the fix keep the import day as their planting date.

## Test organizations counted as real

- "Lorem Ipsum Upland" and "Lorem Ipsum Paldo" came in with a test import.
  `python -m scripts.tools.mark_simulated <organization IDs>` marks them and
  their sites as simulated. It is a dry run until `--apply`. IDs differ in
  every database, so read the names first.
- The rules are in `app/utils/simulated.py`. No total, Excel export or map
  shading counts a simulated site: the dashboards, the CENRO and Provincial
  Overview, the export and the GIS map all leave it out. A new page with
  totals must use `real_sites()`, `real_reports()` or `real_requests()` too.
- A simulated site or organization says "Simulated" where it is listed or
  drawn. A town says "(Simulated)" only when its CENRO has no real site.
- `remove_synthetic` deletes them too, with their reports. Locally the only
  3 monitoring reports are on a Lorem Ipsum site.

## Accounts

- There is no open sign-up and no individual user. A partner account comes
  from an invite link or from registering an organization; staff accounts
  are made in User Management. `users.role` is still `normal_user` for every
  partner account.
- Without an active membership, only `NO_ORG_ENDPOINTS`
  (`app/utils/organization.py`) and the pages guests see are open.
- Verification emails need `MAIL_SERVER` in `.env`. Without it nothing is
  sent: use "Mark email verified" in User Management.

## Barangay names: map files vs database

- No PostGIS (dropped on purpose). Barangay outlines are the GeoJSON
  files in `app/static/geojson/`; they are joined to `location` rows by
  name with `place_key()` (`app/utils/jurisdiction.py`). All 1,365 map
  barangays match (2026-12-01).
- **Burgos "Pao"** has a `location` row (3 simulated sites) but no map
  outline. Left as is.
- **Umingan "Barangays that are Within Banila River"** looks like a junk
  row, but site 75 (CENRO Urdaneta, not simulated) uses it, so it was not
  made inactive. Move that site to the right barangay before retiring it.

## Future work

- **"Use my location"** in the shared place picker: browser geolocation,
  then point-in-polygon on the barangay GeoJSON fills Municipality and
  Barangay for the user to confirm. About 5-7 hours, no new library: the
  point-in-polygon code is already in `app/static/js/request-mode.js`
  (`ringContains`, `featureContains`, `placeFeature`), and the name join
  already exists (`place_key()`; the JS normalizers strip spaces).

## Pending: Step 3 FAQ / tour update

- The Purpose filter now shows **Fuel wood** (14 species) beside Timber
  and Agroforestry, once `load_species_categories --apply` is run.
  Update the Purpose filter FAQ and the tour text to list it. Bamboo is
  defined but hidden until a bamboo species is tagged.
- The 4 mangroves are tagged (researcher-assigned) Agroforestry only
  (Nypa) or Fuel wood only (Api-api, Bakawan Babae, Bakawan Lalake),
  applied with `load_species_categories --sync --apply`. The hard filter
  removes them for non-tidal barangays, so they never appear inland.
