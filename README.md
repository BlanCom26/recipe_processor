# recipe_processor

Local recipe ingestion + API service.

This project converts local recipe documents into structured JSON/NDJSON and serves them over a lightweight Flask API.

## What is in this repo

- `scripts/recipe_pipeline.py`: ingests recipe files and writes normalized JSON/NDJSON.
- `services/recipe_api.py`: local HTTP API for listing/searching recipes and triggering ingestion.
- `RECIPE_PIPELINE.md`: pipeline usage details.
- `RECIPE_API.md`: API usage details.

## What is intentionally NOT committed

This repo is configured to ignore:
- raw recipe docs (`*.docx`, `*.gdoc`, and current extension-less recipe files),
- generated output (`structured/`).

That keeps personal recipe content local while you publish code publicly.

## Quick start

1. Put recipes in a local folder.
2. Run pipeline:

```bash
python3 scripts/recipe_pipeline.py --source "." --out "structured"
```

3. Start API:

```bash
python3 services/recipe_api.py --host 0.0.0.0 --port 8787
```

4. Optional API key:

```bash
export RECIPE_API_KEY="replace-with-local-secret"
python3 services/recipe_api.py --host 0.0.0.0 --port 8787
```

## Raspberry Pi deployment model

- Clone this repo onto the Pi.
- Sync or mount your Google Drive recipe folder onto the Pi (for example via `rclone`), or copy recipe files to a local Pi folder.
- Run the pipeline on that folder, then run the API service.

Example on Pi:

```bash
python3 scripts/recipe_pipeline.py --source "/srv/recipes/raw" --out "/srv/recipes/structured"
python3 services/recipe_api.py --host 0.0.0.0 --port 8787 --source "/srv/recipes/raw" --out "/srv/recipes/structured" --dataset "/srv/recipes/structured/recipes.ndjson"
```

