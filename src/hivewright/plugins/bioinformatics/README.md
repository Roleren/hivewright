# bioinformatics plugin

Enable with `[plugins] enabled = ["bioinformatics"]`. Adds:

- `hivewright source-cache get <kind> <id>`: one shared, rate-limited cache for public records (GEO series and samples,
  SRA run tables, BioProject, BioSample, ENA, PubMed, PMC, Europe PMC, Cellosaurus). Agents never call those services
  directly, so there is one copy and one rate limit. A recall rule reminds agents whenever a prompt mentions such
  accessions. Folder: `[paths].source_cache`.
- `hivewright products`: catalog of stored data products per study (path pattern, columns, key, example), written to
  the hivemind data folder and searchable with `hm -k product`. Driven by `[hivemind].products_root`, `product_scopes`,
  `products_run_regex`. `hm-build` refreshes it daily when the root is set.
- `hivewright run run_r LOG SCRIPT.R ...`: runs an R script under the job reaper with a log file.
- Defaults: `[recall].site_libraries = ["/usr/local/lib/R/site-library"]` (installed-package versions in `recall`),
  catalog skips `site-library`, `STAR_index`, `.Rproj.user`, and indexes `.rds .qs .fst .bed .bigwig .h5` as data.

## R package installs: never replace a package under a running process

R lazy-loads functions from the installed `.rdb` on first use. Replacing a package under a running R session breaks it
("lazy-load database is corrupt"). The generic mechanism (lock + gate, see docs/PROTOCOL.md section 5) applies with
these R specifics:

1. Prefer immutable staged libraries: install into a new directory (clean `git archive`, validate, `chmod -R a-w`) and
   let a new process opt in with `.libPaths(c("<dir>", .libPaths()))`. Record `<dir>.SOURCE.txt` and `<dir>.validation.log`.
2. A write to the site library needs `lock --resource site-library-install`, an acked `request` to every registered agent,
   and `hivewright sync gate /usr/local/lib/R/site-library/<pkg>` printing CLEAR (it checks every process mapping the
   package's shared object, including interactive sessions of other users).
3. A job owner checks, in the fresh process, which library each package was loaded from (`find.package()`) before resuming.
