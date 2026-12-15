from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DEFAULT_TRIANGLE_WARN_ASSET = 150_000
DEFAULT_TRIANGLE_WARN_SCENE = 1_000_000


@dataclass(frozen=True)
class BudgetWarning:
    code: str
    message: str
    node_id: str | None = None
    triangles: int = 0
    threshold: int = 0
    src: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "triangles": self.triangles,
            "threshold": self.threshold,
        }
        if self.node_id is not None:
            d["node_id"] = self.node_id
        if self.src is not None:
            d["src"] = self.src
        return d


@dataclass(frozen=True)
class BudgetReport:
    total_triangles: int
    per_node: dict[str, int]
    warnings: tuple[BudgetWarning, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_triangles": self.total_triangles,
            "per_node": dict(self.per_node),
            "warnings": [w.to_dict() for w in self.warnings],
        }


def _effective_node_triangles(node: dict[str, Any], asset_triangles: dict[str, int] | None = None) -> int | None:
    """Return effective triangle count for an IR node, or None if not counted.

    Rules (ARCHITECTURE.md Sections 24.2 & 28.9):
    - Primitives and groups are not counted.
    - Recipe parts (kind == 'mesh_recipe') use their exact `triangles` field.
    - Asset parts (kind == 'asset') use `geometry.triangles` or `asset_triangles[asset_id]`;
      missing `triangles` gives no warning.
    - `pre_subdivide` multiplies an asset's count by `4 ** levels`.
    """
    geom = node.get("geometry") or {}
    kind = geom.get("kind")

    if kind == "mesh_recipe":
        tris = geom.get("triangles")
        return int(tris) if isinstance(tris, int) and tris >= 0 else None

    if kind == "asset":
        tris = geom.get("triangles")
        if tris is None and asset_triangles is not None:
            aid = geom.get("asset_id")
            if aid is not None:
                tris = asset_triangles.get(aid)
        if not isinstance(tris, int) or tris < 0:
            return None
        pre_sub = node.get("pre_subdivide")
        if isinstance(pre_sub, dict):
            levels = int(pre_sub.get("levels", 0))
            if levels > 0:
                tris = tris * (4**levels)
        return int(tris)

    return None


def check_scene_triangle_budgets(
    ir_objects: list[dict[str, Any]],
    asset_triangles: dict[str, int] | None = None,
    warn_asset: int = DEFAULT_TRIANGLE_WARN_ASSET,
    warn_scene: int = DEFAULT_TRIANGLE_WARN_SCENE,
) -> BudgetReport:
    """Compute scene triangle totals and emit W_HEAVY_ASSET warnings (never errors)."""
    per_node: dict[str, int] = {}
    warnings: list[BudgetWarning] = []
    total = 0

    for node in ir_objects:
        tris = _effective_node_triangles(node, asset_triangles=asset_triangles)
        if tris is None:
            continue
        nid = str(node.get("id", "<unknown>"))
        per_node[nid] = tris
        total += tris
        if tris > warn_asset:
            warnings.append(
                BudgetWarning(
                    code="W_HEAVY_ASSET",
                    message=(
                        f"node '{nid}' has {tris} triangles, exceeding single-asset "
                        f"warning threshold of {warn_asset}"
                    ),
                    node_id=nid,
                    triangles=tris,
                    threshold=warn_asset,
                    src=node.get("src"),
                )
            )

    if total > warn_scene:
        warnings.append(
            BudgetWarning(
                code="W_HEAVY_ASSET",
                message=(
                    f"scene has {total} total triangles across assets and model recipes, "
                    f"exceeding scene warning threshold of {warn_scene}"
                ),
                node_id=None,
                triangles=total,
                threshold=warn_scene,
            )
        )

    return BudgetReport(
        total_triangles=total,
        per_node=per_node,
        warnings=tuple(warnings),
    )
