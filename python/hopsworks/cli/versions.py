"""Version resolution for the ``hops`` CLI: an omitted ``--version`` means the latest.

A destructive command passes ``exact=True``: it never guesses, so an omitted
version is refused when more than one version exists.

The SDK's getters default a missing version to 1 (``get_feature_group``,
``get_feature_view`` and ``get_model`` warn and fetch version 1), and the
lists are not ordered oldest first (the model registry lists newest first), so
neither the getter nor the list's last entry is the latest version.
"""

from __future__ import annotations

from typing import Any

import click


class AmbiguousVersionError(click.ClickException):
    """More than one version exists and the command needs an explicit version."""


# hopsworks-ee RESTCodes.DatasetErrorCode.PATH_NOT_FOUND: a missing HopsFS path is a 400.
PATH_NOT_FOUND = 110018
# RESTCodes.DatasetErrorCode.DATASET_NOT_FOUND: also what the dataset API answers for a
# shared feature store's path, since a store share writes no dataset share.
DATASET_NOT_FOUND = 110011


def error_code(exc: BaseException | None) -> str:
    """The Hopsworks error code of a REST error, or an empty string."""
    return str(getattr(exc, "error_code", "") or "")


def not_found(exc: BaseException) -> bool:
    """The thing asked for does not exist.

    A REST 404 or a missing HopsFS path; anything else is a failed read.
    """
    from hopsworks_common.client.exceptions import RestAPIError

    if not isinstance(exc, RestAPIError):
        return False
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status == 404 or str(getattr(exc, "error_code", "")) == str(PATH_NOT_FOUND)


def _latest(
    items: list[Any] | None,
    kind: str,
    name: str,
    exact: bool,
    version_hint: str = "--version",
) -> Any:
    if not items:
        return None
    if exact and len(items) > 1:
        found = ", ".join(str(v) for v in sorted(item.version for item in items))
        raise AmbiguousVersionError(
            f"{kind} '{name}' has versions {found}; pass {version_hint} to choose one."
        )
    return max(items, key=lambda item: item.version)


def feature_group(
    fs: Any,
    name: str,
    version: int | None,
    exact: bool = False,
    *,
    version_hint: str = "--version",
) -> Any:
    """The feature group at `version`, or its highest version; None when there is none.

    Args:
        fs: The feature store.
        name: The feature group.
        version: Its version; None for the highest.
        exact: Refuse a missing version when there are several.
        version_hint: How the calling command accepts an explicit version.

    Returns:
        The feature group.
    """
    if version is not None:
        # Versions start at 1, and the SDK takes a version of 0 as no version.
        return fs.get_feature_group(name, version=version) if version >= 1 else None
    return _latest(
        fs.get_feature_groups(name), "Feature group", name, exact, version_hint
    )


def feature_view(fs: Any, name: str, version: int | None, exact: bool = False) -> Any:
    """The feature view at `version`, or its highest version; None when there is none.

    Args:
        fs: The feature store.
        name: The feature view.
        version: Its version; None for the highest.
        exact: Refuse a missing version when there are several.

    Returns:
        The feature view.
    """
    if version is not None:
        return fs.get_feature_view(name, version=version)
    return _latest(fs.get_feature_views(name), "Feature view", name, exact)


def model(registry: Any, name: str, version: int | None, exact: bool = False) -> Any:
    """The model at `version`, or its highest version; None when there is none.

    Args:
        registry: The model registry.
        name: The model.
        version: Its version; None for the highest.
        exact: Refuse a missing version when there are several.

    Returns:
        The model.
    """
    if version is not None:
        return registry.get_model(name, version=version)
    return _latest(registry.get_models(name), "Model", name, exact)
