# Handoff notes

## Recommender metrics (Eastern Pangasinan, 478 barangays)

Source A ground truth (published tolerance ranges). Run
`python -m scripts.tools.eval_split` for the full K = 1, 3, 5 tables.

| Version | P@5 | NDCG@5 |
|---|---|---|
| Defense (old salinity label, old species data) | 0.5234 | 0.5351 |
| Fixed salinity label, OLD species data | 0.5841 | 0.6044 |
| Fixed salinity label, NEW species data | 0.5444 | 0.5533 |
| EcoCrop soil classes (28 species) | pending re-seed | pending re-seed |

The label fix (row 1 to row 2) only corrects how relevance is judged; the effect of the new species data is row 2 to row 3.

Drop explained by midpoint cosine vs wide absolute ranges; range-based ranking rejected as circular with the range-based label. Future work: Gower + CENRO field validation.

All 1,199 barangays (P@5 / NDCG@5):

| Version | P@5 | NDCG@5 |
|---|---|---|
| Defense | 0.4857 | 0.5104 |
| Fixed label, OLD data | 0.5556 | 0.5809 |
| Fixed label, NEW data | 0.5134 | 0.5338 |
| EcoCrop soil classes | pending re-seed | pending re-seed |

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

## Pending: Step 3 FAQ / tour update

- The Purpose filter now shows **Fuel wood** (14 species) beside Timber
  and Agroforestry, once `load_species_categories --apply` is run.
  Update the Purpose filter FAQ and the tour text to list it. Bamboo is
  defined but hidden until a bamboo species is tagged.
- The 4 mangroves are tagged (researcher-assigned) Agroforestry only
  (Nypa) or Fuel wood only (Api-api, Bakawan Babae, Bakawan Lalake),
  applied with `load_species_categories --sync --apply`. The hard filter
  removes them for non-tidal barangays, so they never appear inland.
