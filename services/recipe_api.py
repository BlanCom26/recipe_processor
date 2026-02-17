#!/usr/bin/env python3
"""Local recipe API for querying normalized recipe data."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import Flask, abort, jsonify, request, send_file


DEFAULT_DATASET = "structured/recipes.ndjson"
DEFAULT_SOURCE = "."
DEFAULT_OUT = "structured"
DEFAULT_PORT = 8787
API_KEY_ENV = "RECIPE_API_KEY"
HEADER_KEY = "X-API-Key"
OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.yaml"


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def tokenize(text: str) -> set[str]:
    buf = []
    token = []
    for ch in text.lower():
        if ch.isalnum():
            token.append(ch)
        elif token:
            buf.append("".join(token))
            token = []
    if token:
        buf.append("".join(token))
    return {w for w in buf if len(w) > 1}


@dataclass
class RecipeStore:
    dataset_path: Path
    source_dir: Path
    out_dir: Path
    pipeline_script: Path
    lock: threading.Lock = threading.Lock()
    loaded_at_utc: str | None = None
    recipes: list[dict[str, Any]] = None
    by_id: dict[str, dict[str, Any]] = None
    search_index: dict[str, set[str]] = None

    def __post_init__(self) -> None:
        self.recipes = []
        self.by_id = {}
        self.search_index = {}

    def load(self) -> int:
        recipes: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        search_index: dict[str, set[str]] = {}

        if not self.dataset_path.exists():
            raise FileNotFoundError(f"Dataset not found: {self.dataset_path}")

        with self.dataset_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                payload = json.loads(line)
                rid = payload.get("recipe_id")
                if not rid:
                    continue
                recipes.append(payload)
                by_id[rid] = payload

                searchable = " ".join(
                    [
                        payload.get("title") or "",
                        " ".join(payload.get("ingredients") or []),
                        " ".join(payload.get("steps") or []),
                        " ".join(payload.get("notes") or []),
                    ]
                )
                search_index[rid] = tokenize(searchable)

        with self.lock:
            self.recipes = recipes
            self.by_id = by_id
            self.search_index = search_index
            self.loaded_at_utc = now_iso()
        return len(recipes)

    def stats(self) -> dict[str, Any]:
        with self.lock:
            return {
                "recipes": len(self.recipes),
                "loaded_at_utc": self.loaded_at_utc,
                "dataset_path": str(self.dataset_path),
            }

    def list_recipes(self, q: str | None, limit: int, offset: int) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.recipes[:]
            if q:
                terms = tokenize(q)
                if terms:
                    rows = [r for r in rows if terms.issubset(self.search_index.get(r["recipe_id"], set()))]
            rows = rows[offset : offset + limit]
            return [summarize_recipe(r) for r in rows]

    def get_recipe(self, recipe_id: str) -> dict[str, Any] | None:
        with self.lock:
            return self.by_id.get(recipe_id)

    def search(self, q: str, limit: int) -> list[dict[str, Any]]:
        terms = tokenize(q)
        if not terms:
            return []

        scored: list[tuple[int, dict[str, Any]]] = []
        with self.lock:
            for r in self.recipes:
                rid = r["recipe_id"]
                tok = self.search_index.get(rid, set())
                overlap = terms.intersection(tok)
                if not overlap:
                    continue
                score = len(overlap)
                scored.append((score, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [summarize_recipe(r, score=s) for s, r in scored[:limit]]

    def run_ingest(self) -> dict[str, Any]:
        state_path = self.out_dir / ".pipeline_state.json"
        cmd = [
            "python3",
            str(self.pipeline_script),
            "--source",
            str(self.source_dir),
            "--out",
            str(self.out_dir),
            "--state",
            str(state_path),
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(self.source_dir),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        result = {
            "return_code": proc.returncode,
            "stdout": proc.stdout.strip().splitlines()[-15:],
            "stderr": proc.stderr.strip().splitlines()[-15:],
        }
        if proc.returncode != 0:
            return result
        self.load()
        return result


def summarize_recipe(recipe: dict[str, Any], score: int | None = None) -> dict[str, Any]:
    out = {
        "recipe_id": recipe.get("recipe_id"),
        "title": recipe.get("title"),
        "servings": recipe.get("servings"),
        "total_time_text": recipe.get("total_time_text"),
        "ingredient_count": len(recipe.get("ingredients") or []),
        "step_count": len(recipe.get("steps") or []),
        "source_file": (recipe.get("source") or {}).get("file_name"),
    }
    if score is not None:
        out["score"] = score
    return out


def create_app(store: RecipeStore, api_key: str | None) -> Flask:
    app = Flask(__name__)

    @app.before_request
    def enforce_api_key() -> None:
        if not api_key:
            return
        if request.path in {"/", "/health", "/openapi.yaml"}:
            return
        supplied = request.headers.get(HEADER_KEY)
        if supplied != api_key:
            abort(401, description=f"Unauthorized. Provide {HEADER_KEY}.")

    @app.get("/health")
    def health() -> Any:
        return jsonify({"ok": True, "time_utc": now_iso(), **store.stats()})

    @app.get("/")
    def index() -> Any:
        return jsonify(
            {
                "service": "recipe_processor_api",
                "docs": "/openapi.yaml",
                "health": "/health",
                "list_recipes": "/recipes?limit=25&offset=0",
                "search": {"method": "POST", "path": "/search", "body_example": {"q": "harissa shrimp", "limit": 10}},
                "notes": "Most routes require X-API-Key when API key auth is enabled.",
            }
        )

    @app.get("/openapi.yaml")
    def openapi_spec() -> Any:
        if not OPENAPI_PATH.exists():
            abort(404, description="openapi.yaml not found")
        return send_file(OPENAPI_PATH, mimetype="application/yaml")

    @app.get("/recipes")
    def list_recipes() -> Any:
        q = (request.args.get("q") or "").strip() or None
        limit = min(max(int(request.args.get("limit", 25)), 1), 200)
        offset = max(int(request.args.get("offset", 0)), 0)
        rows = store.list_recipes(q=q, limit=limit, offset=offset)
        return jsonify({"count": len(rows), "items": rows})

    @app.get("/recipes/<recipe_id>")
    def get_recipe(recipe_id: str) -> Any:
        row = store.get_recipe(recipe_id)
        if not row:
            abort(404, description=f"recipe_id not found: {recipe_id}")
        return jsonify(row)

    @app.post("/search")
    def search() -> Any:
        body = request.get_json(silent=True) or {}
        q = (body.get("q") or "").strip()
        if not q:
            abort(400, description="Request JSON must include non-empty 'q'.")
        limit = min(max(int(body.get("limit", 10)), 1), 100)
        rows = store.search(q=q, limit=limit)
        return jsonify({"count": len(rows), "items": rows})

    @app.post("/reload")
    def reload_dataset() -> Any:
        count = store.load()
        return jsonify({"ok": True, "recipes": count, "loaded_at_utc": store.loaded_at_utc})

    @app.post("/ingest")
    def ingest() -> Any:
        result = store.run_ingest()
        status = 200 if result["return_code"] == 0 else 500
        return jsonify({"ok": result["return_code"] == 0, **result, **store.stats()}), status

    return app


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run local recipe API service.")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--dataset", default=DEFAULT_DATASET)
    p.add_argument("--source", default=DEFAULT_SOURCE)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--pipeline-script", default="scripts/recipe_pipeline.py")
    p.add_argument("--api-key", default=None, help=f"If omitted, reads {API_KEY_ENV}.")
    return p.parse_args()


def build_store(dataset: str, source: str, out: str, pipeline_script: str) -> RecipeStore:
    root = Path.cwd()
    dataset_path = (root / dataset).resolve()
    source_dir = (root / source).resolve()
    out_dir = (root / out).resolve()
    pipeline_script_path = (root / pipeline_script).resolve()

    if not pipeline_script_path.exists():
        raise FileNotFoundError(f"Missing pipeline script: {pipeline_script_path}")

    store = RecipeStore(
        dataset_path=dataset_path,
        source_dir=source_dir,
        out_dir=out_dir,
        pipeline_script=pipeline_script_path,
    )
    store.load()
    return store


def app_from_env() -> Flask:
    dataset = os.getenv("RECIPE_DATASET", DEFAULT_DATASET)
    source = os.getenv("RECIPE_SOURCE", DEFAULT_SOURCE)
    out = os.getenv("RECIPE_OUT", DEFAULT_OUT)
    pipeline_script = os.getenv("RECIPE_PIPELINE_SCRIPT", "scripts/recipe_pipeline.py")
    api_key = os.getenv(API_KEY_ENV)
    store = build_store(dataset=dataset, source=source, out=out, pipeline_script=pipeline_script)
    return create_app(store=store, api_key=api_key)


def main() -> int:
    args = parse_args()
    store = build_store(
        dataset=args.dataset,
        source=args.source,
        out=args.out,
        pipeline_script=args.pipeline_script,
    )
    api_key = args.api_key or os.getenv(API_KEY_ENV)
    app = create_app(store=store, api_key=api_key)
    app.run(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
