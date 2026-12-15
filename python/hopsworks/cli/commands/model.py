"""``hops model`` — model registry read and write commands.

The SDK's ``ModelRegistry`` only exposes ``get_model(name, version)`` and
``get_models(name)`` — there is no list-all-models method. For ``hops model
list`` we hit the REST endpoint directly. ``register``/``download``/``delete``
drive the framework-specific ``create_model`` + ``save`` SDK flow in-process.
``search``/``import`` read the Hugging Face Hub's public API with urllib; no token.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import click
from hopsworks.cli import lineage, output, session, versions
from hopsworks.cli.commands.job import _ts_label, _ts_or_none


@click.group("model")
def model_group() -> None:
    """Models in the model registry."""


@model_group.command("list")
@click.pass_context
def model_list(ctx: click.Context) -> None:
    """List every model registered in the active project.

    \f
    Args:
        ctx: Click context.
    """
    project = session.get_project(ctx)
    items = _list_models(project)
    rows = []
    for m in items:
        metrics = m.get("metrics") or {}
        rows.append(
            [
                m.get("name", "?"),
                m.get("version", "?"),
                m.get("framework", "-"),
                _short_metrics(metrics),
                _ts_label(m.get("created")),
            ]
        )
    output.print_table(["NAME", "VERSION", "FRAMEWORK", "METRICS", "CREATED"], rows)


@model_group.command("info")
@click.argument("name")
@click.option("--version", type=int, help="Model version; defaults to latest.")
@click.pass_context
def model_info(ctx: click.Context, name: str, version: int | None) -> None:
    """Show details for a single model version.

    \f
    Args:
        ctx: Click context.
        name: Model name.
        version: Specific version; latest if omitted.
    """
    project = session.get_project(ctx)
    mr = project.get_model_registry()
    try:
        model = versions.model(mr, name, version)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not find model '{name}': {exc}") from exc

    if model is None:
        label = f"'{name}'" if version is None else f"'{name}' version {version}"
        raise click.ClickException(f"Model {label} not found.")

    if output.JSON_MODE:
        output.print_json({**_model_to_dict(model), "images": _images(project, model)})
        return

    rows = [
        ["Name", getattr(model, "name", "?")],
        ["Version", getattr(model, "version", "?")],
        ["Framework", getattr(model, "framework", "-")],
        ["Created", _ts_label(getattr(model, "created", None))],
        ["Feature view", _feature_view_label(model)],
        ["Training dataset", getattr(model, "training_dataset_version", None) or "-"],
        ["Metrics", _short_metrics(getattr(model, "training_metrics", {}) or {}, None)],
        ["Description", output.first_line(getattr(model, "description", ""))],
        ["Tags", output.format_mapping(output.read_tags(model))],
        ["Images", ", ".join(_images(project, model)) or "-"],
    ]
    output.print_table(["FIELD", "VALUE"], rows)


@model_group.command("runs")
@click.argument("name")
@click.option("--sweep", help="Only the runs of this sweep id.")
@click.option(
    "--sort",
    help="Metric to rank by; defaults to the metric each run.json names.",
)
@click.pass_context
def model_runs(
    ctx: click.Context, name: str, sweep: str | None, sort: str | None
) -> None:
    """List the runs of model NAME, its versions, best first.

    Each version is one run. Its run.json (written next to the model files at
    registration) gives the run and sweep ids, the candidate and its params, and
    the trials of its parameter grid (TRIALS: finished/total); a version without
    one shows its metrics and description only.

    \f
    Args:
        ctx: Click context.
        name: Model name, the experiment.
        sweep: Only this sweep's runs.
        sort: Metric to rank by.
    """
    project = session.get_project(ctx)
    try:
        models = project.get_model_registry().get_models(name) or []
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not find model '{name}': {exc}") from exc
    runs = _runs(project, models)
    if sweep:
        runs = [r for r in runs if r.get("sweep_id") == sweep]
    metric = sort or next((r["metric"] for r in runs if r.get("metric")), None)
    lower = bool(sort is None and runs and runs[0].get("metric_goal") == "min")
    ranked = [
        r for r in runs if metric and isinstance(r["metrics"].get(metric), (int, float))
    ]
    ranked.sort(key=lambda r: r["metrics"][metric], reverse=not lower)
    if ranked:
        ranked[0]["best"] = True
    runs = ranked + [r for r in runs if r not in ranked]
    if output.JSON_MODE:
        output.print_json(runs)
        return
    if not runs:
        output.info(
            f"No runs of '{name}'" + (f" in sweep {sweep}" if sweep else "") + "."
        )
        return
    output.print_table(
        [
            "VERSION",
            "RUN",
            "SWEEP",
            "CANDIDATE",
            "PARAMS",
            metric or "METRICS",
            "BASELINE",
            "TRIALS",
            "TD",
            "CREATED",
        ],
        [
            [
                f"{r['version']}{' *' if r.get('best') else ''}",
                r.get("run_id") or "-",
                r.get("sweep_id") or "-",
                r.get("candidate") or output.first_line(r.get("description") or "-"),
                output.format_mapping(r.get("params") or {}) or "-",
                r["metrics"].get(metric, "-")
                if metric
                else _short_metrics(r["metrics"]),
                _baseline(r),
                _trials(r),
                r.get("training_dataset_version") or "-",
                _ts_label(r.get("created")),
            ]
            for r in runs
        ],
    )
    if ranked:
        output.info(f"* best by {metric}")


def _runs(project: Any, models: list[Any]) -> list[dict[str, Any]]:
    """One record per model version: its registry fields merged with its run.json."""
    from concurrent.futures import ThreadPoolExecutor

    dataset_api = project.get_dataset_api()

    def record(model: Any) -> dict[str, Any]:
        run: dict[str, Any] = {}
        try:
            # save() puts the model directory's files under Files/.
            response = dataset_api.read_content(f"{model.version_path}/Files/run.json")
            if response is not None:
                run = json.loads(response.content)
        except Exception as exc:  # noqa: BLE001
            if not versions.not_found(
                exc
            ):  # a version registered without run.json has none
                raise click.ClickException(
                    f"The run.json of {model.name} v{model.version} could not be read: {exc}"
                ) from exc
        return {
            **run,
            "version": model.version,
            "metrics": dict(getattr(model, "training_metrics", None) or {}),
            "description": getattr(model, "description", None),
            "training_dataset_version": getattr(model, "training_dataset_version", None)
            or run.get("training_dataset_version"),
            "created": _ts_or_none(getattr(model, "created", None)),
            "best": False,
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(record, models))


def _trials(run: dict[str, Any]) -> str:
    """`finished/total` of the trials in a run's run.json (hops-train, "A grid per candidate"); `-` without."""
    trials = run.get("trials")
    if not isinstance(trials, list) or not trials:
        return "-"
    finished = sum(
        1 for t in trials if isinstance(t, dict) and t.get("status") == "finished"
    )
    return f"{finished}/{len(trials)}"


def _baseline(run: dict[str, Any]) -> Any:
    metrics = run["metrics"]
    return metrics.get(
        "test_baseline_accuracy", metrics.get("val_baseline_accuracy", "-")
    )


def _feature_view_label(model: Any) -> str:
    """The feature view the model was trained on, `name vN`, from its provenance; `-` without one."""
    try:
        view = model.get_feature_view(init=False)
    except Exception as exc:  # noqa: BLE001
        return "-" if versions.not_found(exc) else f"could not be read: {exc}"
    return f"{view.name} v{view.version}" if view is not None else "-"


def _list_models(project: Any) -> list[dict[str, Any]]:
    from hopsworks_common.core import rest

    try:
        mr = project.get_model_registry()
    except Exception as exc:  # noqa: BLE001
        if session.no_models_dataset(exc):
            return []
        raise
    mr_id = getattr(mr, "model_registry_id", None) or getattr(mr, "id", None)
    if mr_id is None:
        return []
    try:
        payload = rest._send_request(
            "GET", rest._project_path("modelregistries", mr_id, "models")
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list models: {exc}") from exc
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("items") or []
    return []


def _short_metrics(metrics: dict[str, Any], limit: int | None = 3) -> str:
    if not metrics:
        return "-"
    parts = [f"{k}={v}" for k, v in list(metrics.items())[:limit]]
    return ", ".join(parts)


def _images(project: Any, model: Any) -> list[str]:
    """The evaluation images the registry shows with the version: the files under its images/."""
    try:
        # save() puts the model directory's files under Files/.
        paths = project.get_dataset_api().list(f"{model.version_path}/Files/images")
    except Exception as exc:  # noqa: BLE001
        if versions.not_found(exc):  # a version registered without images/
            return []
        raise click.ClickException(
            f"Images of {model.name} v{model.version} could not be read: {exc}"
        ) from exc
    return sorted(p.rsplit("/", 1)[-1] for p in paths)


def _model_to_dict(model: Any) -> dict[str, Any]:
    return {
        "name": getattr(model, "name", None),
        "version": getattr(model, "version", None),
        "framework": getattr(model, "framework", None),
        "created": _ts_or_none(getattr(model, "created", None)),
        "feature_view": _feature_view_label(model),
        "training_dataset_version": getattr(model, "training_dataset_version", None),
        "metrics": dict(getattr(model, "training_metrics", {}) or {}),
        "description": getattr(model, "description", None),
        "tags": output.read_tags(model),
    }


# region Write commands


_FRAMEWORK_ATTRS = {
    "sklearn": "sklearn",
    "scikit-learn": "sklearn",
    "tensorflow": "tensorflow",
    "tf": "tensorflow",
    "keras": "tensorflow",
    "torch": "torch",
    "pytorch": "torch",
    "python": "python",
    "llm": "llm",
    "triton": "triton",
}


@model_group.command("register")
@click.argument("name")
@click.argument("path", type=click.Path(exists=True))
@click.option(
    "--framework",
    type=click.Choice(sorted(set(_FRAMEWORK_ATTRS)), case_sensitive=False),
    default="python",
    show_default=True,
    help="ML framework category.",
)
@click.option(
    "--metrics",
    "metrics_spec",
    help='Comma-separated metrics, e.g. "accuracy=0.95,auc=0.91".',
)
@click.option("--description", default="", help="Model description.")
@click.option("--feature-view", "feature_view", help="Feature view used for training.")
@click.option(
    "--td-version",
    "td_version",
    type=int,
    help="Training dataset version used for training.",
)
@click.option(
    "--input-example",
    "input_example_path",
    type=click.Path(exists=True),
    help="JSON file with a representative input example.",
)
@click.option("--version", type=int, help="Force a specific model version.")
@click.pass_context
def model_register(
    ctx: click.Context,
    name: str,
    path: str,
    framework: str,
    metrics_spec: str | None,
    description: str,
    feature_view: str | None,
    td_version: int | None,
    input_example_path: str | None,
    version: int | None,
) -> None:
    """Upload a trained model to the model registry.

    \f
    Args:
        ctx: Click context.
        name: Model name.
        path: Local path to the model artifact (file or directory).
        framework: ML framework category (`sklearn`/`tensorflow`/`torch`/`python`/`llm`/`triton`).
        metrics_spec: Metrics as `key=value` pairs.
        description: Description string.
        feature_view: Feature view the model was trained on.
        td_version: Training dataset version used for training.
        input_example_path: JSON file holding a representative input.
        version: Explicit model version.
    """
    project = session.get_project(ctx)
    mr = project.get_model_registry()
    framework_key = _FRAMEWORK_ATTRS[framework.lower()]
    registry_section = getattr(mr, framework_key, None)
    if registry_section is None:
        raise click.ClickException(f"Framework '{framework}' not supported by the SDK.")

    metrics = _parse_metrics(metrics_spec)
    input_example = None
    if input_example_path:
        try:
            input_example = json.loads(
                Path(input_example_path).read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise click.ClickException(f"Invalid input example: {exc}") from exc

    fv_obj = None
    if feature_view:
        fs = project.get_feature_store()
        try:
            fv_obj = versions.feature_view(fs, feature_view, None)
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not find feature view '{feature_view}': {exc}"
            ) from exc
        if fv_obj is None:
            raise click.ClickException(f"Feature view '{feature_view}' not found.")

    try:
        model = registry_section.create_model(
            name=name,
            version=version,
            metrics=metrics or None,
            description=description,
            input_example=input_example,
            feature_view=fv_obj,
            training_dataset_version=td_version,
        )
        model.save(path)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not register model '{name}': {exc}") from exc

    output.success(
        "✓ Registered model %s v%s",
        getattr(model, "name", name),
        getattr(model, "version", "?"),
    )


@model_group.command("download")
@click.argument("name")
@click.option("--version", type=int, help="Model version; latest if omitted.")
@click.option(
    "--output",
    "output_dir",
    type=click.Path(),
    help="Destination directory. Defaults to the SDK's temp dir.",
)
@click.pass_context
def model_download(
    ctx: click.Context, name: str, version: int | None, output_dir: str | None
) -> None:
    """Download a model artifact from the registry.

    \f
    Args:
        ctx: Click context.
        name: Model name.
        version: Model version.
        output_dir: Local destination path.
    """
    model = _get_model(ctx, name, version)
    try:
        path = model.download(local_path=output_dir)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not download model '{name}': {exc}") from exc
    output.success("✓ Downloaded model %s to %s", name, path)


@model_group.command("delete")
@click.argument("name")
@click.option("--version", type=int, required=True, help="Model version to delete.")
@click.option("--yes", is_flag=True, help="Skip confirmation prompt.")
@click.pass_context
def model_delete(ctx: click.Context, name: str, version: int, yes: bool) -> None:
    """Delete a single model version.

    \f
    Args:
        ctx: Click context.
        name: Model name.
        version: Model version.
        yes: Skip confirmation when True.
    """
    model = _get_model(ctx, name, version)
    if not yes:
        output.confirm(f"Delete model '{name}' v{version}?")
    try:
        model.delete()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not delete model '{name}': {exc}") from exc
    output.success("✓ Deleted model %s v%s", name, version)


@model_group.command("lineage")
@click.argument("name")
@click.option("--version", type=int, help="Model version; defaults to latest.")
@click.pass_context
def model_lineage(ctx: click.Context, name: str, version: int | None) -> None:
    """Show upstream lineage for a model.

    Upstream covers the feature view and training dataset the model was
    trained from.

    \f
    Args:
        ctx: Click context.
        name: Model name.
        version: Specific version; latest if omitted.
    """
    model = _get_model(ctx, name, version)
    label = f"model {getattr(model, 'name', name)} v{getattr(model, 'version', '?')}"
    sections = [
        (
            "upstream",
            "feature_view",
            lineage.fetch(model.get_feature_view_provenance),
        ),
        (
            "upstream",
            "training_dataset",
            lineage.fetch(model.get_training_dataset_provenance),
        ),
    ]
    lineage.render(label, sections)


def _get_model(ctx: click.Context, name: str, version: int | None) -> Any:
    project = session.get_project(ctx)
    mr = project.get_model_registry()
    try:
        model = versions.model(mr, name, version)
        if model is None:
            raise click.ClickException(f"Model '{name}' not found.")
        return model
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not find model '{name}': {exc}") from exc


def _parse_metrics(spec: str | None) -> dict[str, float]:
    if not spec:
        return {}
    out: dict[str, float] = {}
    for item in spec.split(","):
        item = item.strip()
        if not item or "=" not in item:
            continue
        key, _, value = item.partition("=")
        try:
            out[key.strip()] = float(value)
        except ValueError as exc:
            raise click.BadParameter(
                f"Metric '{item}' must be 'name=number': {exc}",
                param_hint="--metrics",
            ) from exc
    return out


# region Hugging Face


_HF_ENDPOINT = "https://huggingface.co"
_HF_TIMEOUT = 10.0
_HF_CONFIG_FILES = (
    "config.json",
    "preprocessor_config.json",
    "tokenizer*.json",
    "tokenizer.model",
    "special_tokens_map.json",
    "vocab*",
    "merges.txt",
    "generation_config.json",
    "README.md",
)
# One format wins: the first present, in this order.
_HF_WEIGHT_FORMATS = (
    ("*.safetensors",),
    ("pytorch_model*.bin",),
    ("tf_model.h5",),
    ("flax_model*.msgpack",),
    ("*.onnx",),
    ("*.gguf",),
    ("*.tflite",),
)
_SHA = re.compile(r"\b[0-9a-f]{40}\b")


class _HubUnavailable(Exception):
    """The Hub did not answer: a 429, another HTTP error, a timeout or a network error."""


def _hf_get(path: str) -> Any | None:
    """GET a Hub path with no token; the parsed JSON, or None for a 404."""
    base = os.environ.get("HOPS_HF_ENDPOINT") or _HF_ENDPOINT
    timeout = float(os.environ.get("HOPS_HF_TIMEOUT") or _HF_TIMEOUT)
    request = urllib.request.Request(
        base.rstrip("/") + path, headers={"Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise _HubUnavailable(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise _HubUnavailable(str(reason) or type(exc).__name__) from exc


def _hf_model(model_id: str) -> dict[str, Any]:
    """The Hub's record of a repo with its file sizes (``blobs=true``)."""
    quoted = urllib.parse.quote(model_id, safe="/")
    info = _hf_get(f"/api/models/{quoted}?blobs=true")
    if info is None:
        raise click.ClickException(f"Hugging Face model '{model_id}' not found.")
    return info


def _hf_sizes(info: dict[str, Any]) -> dict[str, int]:
    return {
        s["rfilename"]: int(s.get("size") or 0)
        for s in info.get("siblings") or []
        if "rfilename" in s
    }


def _hf_pick(filenames: list[str]) -> tuple[list[str], bool]:
    """The root-level files an import takes, and whether one of them is a weight file."""
    root = [f for f in filenames if "/" not in f]
    picked = [
        f for f in root if any(fnmatch.fnmatchcase(f, g) for g in _HF_CONFIG_FILES)
    ]
    for patterns in _HF_WEIGHT_FORMATS:
        weights = [f for f in root if any(fnmatch.fnmatchcase(f, g) for g in patterns)]
        if weights:
            return sorted(set(picked + weights)), True
    return sorted(picked), False


def _hf_license(info: dict[str, Any]) -> str:
    card = info.get("cardData") or {}
    value = card.get("license")
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    if value:
        return str(value)
    for tag in info.get("tags") or []:
        if tag.startswith("license:"):
            return tag.split(":", 1)[1]
    return "-"


def _hf_labels(model_id: str) -> str:
    config = _hf_get(
        f"/{urllib.parse.quote(model_id, safe='/')}/resolve/main/config.json"
    )
    labels = (config or {}).get("id2label") if isinstance(config, dict) else None
    if not isinstance(labels, dict) or not labels:
        return "-"
    return ", ".join(str(v) for v in list(labels.values())[:8])


def _mb(size: int) -> float:
    return round(size / 1_000_000, 1)


@model_group.command("search")
@click.argument("words", nargs=-1, required=True)
@click.option("--task", help="Hub pipeline tag, for example image-classification.")
@click.option(
    "--limit",
    type=click.IntRange(1, 20),
    default=5,
    show_default=True,
    help="How many models to show.",
)
def model_search(words: tuple[str, ...], task: str | None, limit: int) -> None:
    """Search the Hugging Face Hub for models, most downloaded first.

    Public models only. No token is stored or sent. Sandboxes on one host
    share the Hub's anonymous rate limit; when the Hub does not answer, the
    command prints "No result" and exits 0 so the caller can fall back.

    \f
    Args:
        words: Search words.
        task: Hub pipeline tag to filter on.
        limit: Maximum number of models.
    """
    query = {"search": " ".join(words)}
    if task:
        query["pipeline_tag"] = task
    query.update(sort="downloads", limit=limit)
    rows = []
    try:
        hits = _hf_get("/api/models?" + urllib.parse.urlencode(query)) or []
        for hit in hits[:limit]:
            model_id = hit["id"]
            info = _hf_model(model_id)
            files, _ = _hf_pick(list(_hf_sizes(info)))
            sizes = _hf_sizes(info)
            rows.append(
                [
                    model_id,
                    hit.get("downloads", info.get("downloads", 0)),
                    _hf_license(info),
                    _mb(sum(sizes[f] for f in files)),
                    hit.get("pipeline_tag") or info.get("pipeline_tag") or "-",
                    _hf_labels(model_id),
                ]
            )
    except _HubUnavailable as exc:
        click.echo(f"No result: the Hugging Face Hub did not answer ({exc}).", err=True)
        rows = []
    output.print_table(
        ["ID", "DOWNLOADS", "LICENSE", "SIZE_MB", "TASK", "LABELS"], rows
    )


@model_group.command("import")
@click.argument("hf_id")
@click.option(
    "--file",
    "files",
    multiple=True,
    help="Repo file to import; repeatable. Replaces the automatic pick and the size cap.",
)
@click.option(
    "--revision", help="Hub branch, tag or commit sha; the default branch if omitted."
)
@click.option(
    "--max-mb",
    type=int,
    default=500,
    show_default=True,
    help="Refuse an automatic pick larger than this many MB.",
)
@click.pass_context
def model_import(
    ctx: click.Context,
    hf_id: str,
    files: tuple[str, ...],
    revision: str | None,
    max_mb: int,
) -> None:
    """Import a public Hugging Face model into the model registry.

    Without --file, takes the root-level config and tokenizer files plus the
    root weight files of the first format present (safetensors, pytorch bin,
    tensorflow h5, flax, onnx, gguf, tflite). Checkpoint subfolders are never
    taken. Public models only: no token is stored or sent.

    \f
    Args:
        ctx: Click context.
        hf_id: Hub repo id, owner/name.
        files: Explicit repo files to import.
        revision: Hub branch, tag or commit sha.
        max_mb: Size cap for the automatic pick.
    """
    try:
        info = _hf_model(hf_id)
    except _HubUnavailable as exc:
        raise click.ClickException(
            f"The Hugging Face Hub did not answer ({exc})."
        ) from exc
    sizes = _hf_sizes(info)
    if files:
        selected = list(files)
    else:
        selected, has_weights = _hf_pick(list(sizes))
        if not has_weights:
            raise click.ClickException(
                f"No weight file at the root of '{hf_id}'; name the files with --file."
            )
        total = sum(sizes[f] for f in selected)
        if total > max_mb * 1_000_000:
            raise click.ClickException(
                f"Import of '{hf_id}' is {_mb(total)} MB, over --max-mb {max_mb}; "
                "raise --max-mb or name the files with --file."
            )
    project = session.get_project(ctx)
    mr = project.get_model_registry()
    started = time.monotonic()
    try:
        with output.sdk_quiet():
            model = mr.hf_download(
                hf_id,
                selected_filenames=selected,
                revision=revision,
                poll_interval=2,
            )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not import '{hf_id}': {exc}") from exc
    seconds = round(time.monotonic() - started, 1)
    found = _SHA.search(str(getattr(model, "description", "") or ""))
    output.print_table(
        ["NAME", "VERSION", "FRAMEWORK", "REVISION", "SIZE_MB", "SECONDS"],
        [
            [
                getattr(model, "name", "?"),
                getattr(model, "version", "?"),
                getattr(model, "framework", None) or "-",
                found.group(0) if found else (revision or "-"),
                _mb(sum(sizes.get(f, 0) for f in selected)),
                seconds,
            ]
        ],
    )


# endregion
