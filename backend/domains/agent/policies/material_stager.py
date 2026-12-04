"""绑定材料只读挂载入沙箱 inputs/ 策略（C2）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def stage_materials_to_workspace(
    *,
    execution_tools: Any,
    run_id: str,
    account_id: str | None,
    conversation_id: str | None,
    parsed_materials: dict[str, Any],
    material_refs: list[Any],
) -> tuple[Path | None, list[dict[str, Any]]]:
    """将绑定材料原件及解析全文写入 <workspace>/inputs/（只读），返回挂载清单。"""
    if execution_tools is None or not hasattr(execution_tools, "stage_inputs"):
        return None, []
    inputs_payload: list[dict[str, Any]] = []
    refs_by_id = {getattr(ref, "material_id", None): ref for ref in material_refs}
    for mat_id, parsed in parsed_materials.items():
        if str(mat_id).startswith(("context:", "pasted-")):
            continue
        manifest = getattr(parsed, "manifest", None)
        filename = getattr(manifest, "name", None) or f"{mat_id}.txt"
        raw_bytes: bytes | None = None
        ref = refs_by_id.get(mat_id)
        uri = getattr(ref, "uri", None) or getattr(manifest, "uri", None)
        if isinstance(uri, str) and uri.strip():
            raw_path = Path(uri)
            if raw_path.is_file():
                raw_bytes = raw_path.read_bytes()
        units = getattr(parsed, "units", ()) or ()
        md_lines = [str(getattr(u, "text", "") or "").strip() for u in units]
        markdown_text = "\n\n".join(line for line in md_lines if line)
        if not markdown_text and raw_bytes is None:
            continue
        inputs_payload.append(
            {
                "material_id": mat_id,
                "filename": filename,
                "raw_bytes": raw_bytes,
                "markdown_text": markdown_text,
            }
        )
    if not inputs_payload:
        return None, []
    root = execution_tools.stage_inputs(
        run_id=run_id,
        account_id=account_id,
        conversation_id=conversation_id,
        inputs=inputs_payload,
    )
    inputs_dir = root / "inputs"
    entries = sorted(p.name for p in inputs_dir.iterdir() if p.is_file()) if inputs_dir.is_dir() else []
    staged = [
        {
            "material_id": item["material_id"],
            "filename": item["filename"],
            "inputs_files": [f"inputs/{name}" for name in entries],
            "chars": len(item.get("markdown_text") or ""),
        }
        for item in inputs_payload
    ]
    return root, staged
