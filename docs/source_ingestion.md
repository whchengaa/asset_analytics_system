# Source ingestion

Maintained collection/export utilities live in `src/source_ingestion`, alongside the independent `market_analysis` package. Source archives remain in their existing top-level directories. This package does not fetch stock prices, modify the price registry, or put source screenshots into the market chart object store.

## Setup and commands

From the project checkout:

```bash
cd /Users/calvin/Documents/investment-analysis/asset_analytics_system
uv sync --extra reports --extra sources --extra dev
uv run --extra sources source-ingestion sources list
uv run --extra sources source-ingestion sources inspect --source reddit_wallstreetbets
uv run --extra sources source-ingestion resources
```

`sources` installs Beautiful Soup for parsing **already-saved** legacy HTML. Ordinary JSON/TSV processing uses Python's standard library. `reports` retains the market PDF recipe dependencies; `dev` provides Ruff. The project keeps its existing local environment and locked dependencies. There is no dependency on the old Investment_Portfolio directory, and no change to global Python or notebook kernels.

Edit `config/sources.toml` to change source URLs, archive destinations, export prefixes/timezones, exclusions or download limits. The source names are:

| Source ID | Archive | Capabilities |
| --- | --- | --- |
| `macro_investment` | `macro_investment_tweets` | Twitter records, media, OCR, Markdown |
| `tech_investment` | `tech_investment_tweets` | Twitter records, media, OCR, Markdown |
| `tech_investment_2` | `tech_investment_2_tweets` | Twitter records, media, OCR, Markdown |
| `serenity` | `serenity_tweets` | Twitter records, saved HTML, media, OCR, Markdown |
| `reddit_valueinvesting` | `reddit` | Reddit records, media, OCR, Markdown |
| `reddit_wallstreetbets` | `reddit` | Reddit records, media, OCR, Markdown |
| `reddit_securityanalysis` | `reddit` | Reddit records, media, OCR, Markdown |
| `reddit_stocks` | `reddit` | Reddit records, media, OCR, Markdown |
| `feedly` | `feedly` | Archive inspection, media, OCR; browser/editorial article workflow |
| `lok_patreon` | `lok_patreon` | Archive inspection, media, OCR; browser/editorial report workflow |
| `gaetano` | `Gaetano_substack` | Archive inspection, media, OCR; browser/editorial article workflow |
| `citrini` | `Citrini_substack` | Archive inspection, media, OCR; browser/editorial article workflow |
| `semianalysis` | `SemiAnalysis_substack` | Archive inspection, media, OCR; browser/editorial article workflow |

The last five are registered destinations, not implemented automatic article collectors. No standalone scripts were found there during migration.

Configuration paths resolve relative to `sources.toml`; manifest paths resolve inside the configured source archive. Explicit CLI input/output paths resolve from the working directory. `--source-root` overrides the archive for a replay. From outside the checkout, set `SOURCE_INGESTION_CONFIG` or put `--config /absolute/path/to/sources.toml` **before** the subcommand.

## Work from saved captures

The following replay reads existing records and images, writes a new export and processing artifacts, and makes no network requests:

```bash
uv run --extra sources source-ingestion process \
  --source tech_investment_2 \
  --input /Users/calvin/Documents/investment-analysis/tech_investment_2_tweets/data/records_2026-11-07T02-55_2026-11-08T03-48.json \
  --manifest /Users/calvin/Documents/investment-analysis/tech_investment_2_tweets/data/image_manifest_2026-11-08T03-48.json \
  --output /Users/calvin/Documents/investment-analysis/asset_analytics_system/output/validation/source_ingestion/example_replay.md \
  --allow-partial
```

`process` prepares normalized JSON and a manifest, exports Markdown, then validates it. Intermediate artifacts default to a new timestamped `data/process_*` directory within that source archive. `--work-dir /absolute/new/directory` overrides it. Add `--download` to enable media downloads or `--ocr` to run local Vision OCR. Neither option visits source pages.

By default, existing captures and exports are not overwritten. A rerun needs a new output name and work directory. To resume media downloads, rerun the separate `download` command with its existing results sidecar. It validates stored checksums before skipping work.

The stages are also available individually:

```text
source-ingestion prepare  --source SOURCE --input CAPTURE [--manifest MANIFEST] [--output NORMALIZED_JSON]
source-ingestion download --source SOURCE --manifest MANIFEST [--output RESULTS_JSON] [--workers 4]
source-ingestion ocr      --source SOURCE --manifest MANIFEST [--output OCR_JSON] [--languages en-US]
source-ingestion export   --source SOURCE --input CAPTURE [--manifest MANIFEST] [--ocr-input OCR_JSON] [--output MARKDOWN]
source-ingestion validate --source SOURCE --input CAPTURE [--manifest MANIFEST] [--markdown MARKDOWN] [--output AUDIT_JSON]
```

Prefix these with `uv run --extra sources` in the project directory. Paths in the examples above are placeholders except for the explicit replay example. `--help` on each subcommand describes its arguments.

Normal exports use `<prefix>_<exclusive-cutoff YYYY-MM-DDTHH-MM>_<capture-through YYYY-MM-DDTHH-MM>.md` in the source's configured timezone. Macro Investment currently uses Asia/Hong_Kong; the tech-investment and Reddit exports use UTC. Records retain their original timestamp offsets and precision. Legacy inputs without both window endpoints need explicit `--cutoff` and `--through`, or an explicit `--output` for a historical replay. Bounds require timezones and filter as `cutoff < publication <= through`. Unknown publication dates cannot silently pass a date filter. An empty capture is valid and is exported explicitly.

Exit codes:

- `0`: stage succeeded; with `--allow-partial`, disclosed coverage/media gaps are accepted for an intentional replay.
- `2`: invalid input, structural inconsistency, output collision, or execution failure.
- `3`: partial coverage, unverified posts, missing media, failed downloads/OCR, or pending work.

`--allow-partial` never suppresses structural errors. Always inspect the returned warnings. A correctly generated historical export is not proof that its original capture was complete.

## Browser collection

Use Codex's **built-in browser**, following the current session's browser documentation. The Python CLI does not launch an authenticated browser or fall back to HTTP APIs for post text. There are no active oEmbed/FxTwitter text-fetching clients.

`source-ingestion resources` prints the installed paths for:

- `browser/twitter_list.mjs`: `readCards(tab)` and `captureList({...})`.
- `browser/twitter_detail.mjs`: `readPost(tab, url)`, `capturePost(tab, record)`, `captureDetails({...})`, and the pure verification function.
- `browser/reddit_list.mjs`: `readCards(tab)` and one-step `captureList({...})` for a bounded new-feed interval.
- `browser/reddit_detail.mjs`: `capturePost(tab, record)` and `captureDetails({...})`, which limits each call to 1–5 records and accepts a checkpoint callback.
- `native/vision_ocr.swift`: invoked by the Python OCR wrapper.

Import the JavaScript helper into the supported browser REPL and pass an already initialized built-in-browser tab. Helpers never hardcode a plugin-cache version or select another browser. Example, after selecting the built-in browser using the current tool documentation:

```javascript
const detail = await import('file:///Users/calvin/Documents/investment-analysis/asset_analytics_system/src/source_ingestion/browser/twitter_detail.mjs');
const results = await detail.captureDetails({
  tab,                         // already initialized built-in-browser tab
  records,                     // observed card records: URL, opening text, datetime
  start: 0,
  limit: 10,
  checkpoint: saveCheckpoint,  // caller's atomic filesystem/shell writer
});
```

The helper returns records; save them directly with filesystem/shell tools. Do not use UI editors to create files. In a wheel install, use the path reported by `resources`, not the checkout example above.

List capture requires explicit `cutoff`, `through`, and a `scroll(tab)` callback implemented using the current browser runtime's supported interaction API. It checkpoints after each page, applies configured author exclusions passed by the caller, and stops after bounded stalls/steps. Seeing an old or pinned card is not treated as proof of complete coverage. List records remain previews until detail verification succeeds.

Reddit list capture uses `readCards(tab)` on the built-in browser's `/new/` feed. `captureList({...})` accepts an initialized tab and can checkpoint each observed page; call it in bounded steps while the caller performs browser-supported scrolling. Reddit detail capture opens each post page, verifies the full post ID, title, timestamp and visible card-text opening, expands available text, and walks observed gallery slides in order. Pass a checkpoint callback to `captureDetails({...})` so every detail result is written before the helper starts the next record. These helpers do not launch a browser or fetch source text over HTTP.

Detail capture checks the exact status ID, card opening text, timestamp, and absence of collapsed text. It never substitutes the first unrelated article. Quoted posts are separately opened when a quote URL is available. Missing opening text, inaccessible quotes, wrong pages, and remaining truncation are unresolved. Source screenshots and media-only-looking cards still require human inspection where text or attachment completeness cannot be established automatically. DOM selectors may need maintenance if X changes its interface; failures remain explicit.

For legacy Serenity records that lack ISO publication dates, use `--saved-status-dir /absolute/path/to/serenity_tweets/status` with `prepare` or `process`. The optional HTML parser reads existing `status_<id>.html` files only. It preserves historical parsing behavior without fetching missing pages, does not assume a timezone for an ambiguous human-readable timestamp, and does not label old HTML as newly browser-verified.

## Captures, manifests and media

Normalized captures use `schema_version: 1`, source identity, capture endpoints, coverage evidence, and records. Records retain identity, timestamps, text, quotations, links, ordered media, explicit verification, and the complete original row in `legacy`. Unknown envelope fields remain in `legacy_metadata`; conflicting duplicate captures remain in `variants`. Source exclusions and explicit date-filter exclusions remain recorded separately.

Readers accept lists, URL-keyed maps, `posts`, `records` and `new_posts` envelopes, plus the historical Twitter and Reddit field aliases. No original JSON is rewritten. Numeric-only lines, stock symbols, embedded code fences and Chinese content are preserved. Source-specific formatters handle title/detail/quote differences; reusable formatting is shared.

Manifest readers accept JSON lists or `assets`/`entries`/`images` envelopes, headered TSV, and two-column TSV in either URL/path order. Auto-detection rejects ambiguous column layouts; `download --format` and `ocr --format` can select an explicit format. Existing manifests retain their filenames. Newly generated media names use the post ID and a stable asset-identity digest; pass a historical manifest when replaying old filenames instead of guessing which existing screenshot belongs to an image.

For Reddit, original image assets are preferred over preview variants while retaining observation order. Unknown CDN query parameters are not stripped indiscriminately. Different assets targeting the same filename are rejected. Multiple posts can retain references to one media path without losing their association.

The downloader supports images and PDFs, bounded workers/retries/timeouts/size, temporary-file writes, checksums and result checkpoints. It rejects empty responses and obvious HTML/error payloads. A checksum-verified existing file is reused. Without a known hash, downloaded bytes must match an existing destination before it can be accepted; differing files are preserved and reported as conflicts. Results are written to a separate `*.download-results.json` file, never over the original manifest. Redirects use the standard HTTPS certificate checks.

For a local-only manifest entry with no URL, an existing valid file is hashed and reported as `local_validated` without a network request. This confirms the local bytes, not their original source provenance. A supplied checksum must still match.

If direct media download fails, follow AGENTS.md's built-in-browser download fallback. Confirm the project copy before removing only that specific temporary copy from Downloads. The shared downloader does not delete Downloads files automatically.

## OCR and publication

Vision OCR requires macOS and Swift command-line tools. It stores recognized text, status and image SHA-256 in a new JSON file. Missing, failed and no-text images have distinct statuses. If the sandbox blocks Vision, the command reports failure; running the local OCR command with normal macOS access can resolve that limitation.

Raw OCR is a review artifact. An OCR entry is published below its matching image only after `reviewed` is set to `true` and `publication_text` is supplied. Use that field for an appropriate visible-text transcription or a brief excerpt plus summary of a long third-party article screenshot. Image checksums must still match. Old unchecksummed OCR is retained but requires review before publication; filenames alone never authorize reuse.

Ordered `blocks` support `{ "type": "text", "text": "..." }` and `{ "type": "image", "asset_id": "..." }` (or `path`). Inline images are matched to the manifest. Duplicate/unknown image blocks fail. With no blocks, observed post attachments follow the post and quotes in their manifest order. Validators check the resulting local links and sequence.

## Source-specific rules

AGENTS.md remains authoritative. In particular:

- Reddit cutoff discovery uses the newest post timestamp in the latest matching export for **that subreddit**, never another subreddit or file modification time. Missing precise timestamps are reported instead of guessed. Access errors and incomplete attachment coverage remain visible.
- Feedly uses the latest export window, UTC naming, original-article reading and one detailed summary Markdown per fetch. Preserve numeric claims, units and attribution; distinguish previews and conflicts. WSJ authentication requires the user to sign in in the built-in browser.
- Lok Patreon requires complete accessible original Chinese, exact post identity, full detail-page image order, asset/download/manifest/embed reconciliation, and non-empty text from every PDF page for 美股盤前速報. Do not translate these reports.
- Substack summaries preserve accessible content and clearly distinguish previews. Daily Update posts use Markdown and skip PDFs. Gaetano/Citrini PDFs go directly into each publisher's `pending to kindle` directory as `YYYYMM-<Post Title>.pdf`; reconstructed images keep their inline order.

The registered article sources intentionally have no generic `export` adapter. Their editorial and PDF-specific checks must be performed in the established browser workflow; sharing media/OCR utilities does not replace those steps.

## Validation and rollback

```bash
MPLBACKEND=Agg uv run --extra sources --extra dev python -m unittest discover -s tests -v
node --test tests/source_tools/browser.test.mjs
uv run --extra dev ruff check src/source_ingestion tests/source_tools
uv run --extra sources python migration/source_ingestion/audit_migration.py verify
uv run market-analysis assets audit
```

Migration artifacts are under `migration/source_ingestion`: original script checksums/functions, a rollback tar archive, the old-file-to-replacement mapping, original project metadata, and preservation checks. Replays and test/browser/OCR evidence are under `output/validation/source_ingestion`. Replays disclose historical missing-media/verification gaps and do not recapture or silently repair old source material.

To recover an original script, inspect `original_scripts.tar.gz` and extract the specific recorded member into the project root. Its checksum is in `inventory.json`. The archive contains only the 26 original scripts, not a duplicate of the source data. Project metadata before integration is retained alongside it. Restoring scripts does not require reverting the market package or its data.
