"""Configurable Gemini file-size target profiles and access-location labeling."""

from dataclasses import dataclass
from typing import Dict, Optional


@dataclass(frozen=True)
class TargetProfile:
    key: str
    max_mb: float
    access_location: str
    description: str
    gs_presets: tuple[str, ...] = ("/printer", "/ebook", "/screen")

    @property
    def max_bytes(self) -> int:
        return int(self.max_mb * 1024 * 1024)


PROFILES: Dict[str, TargetProfile] = {
    "drive": TargetProfile(
        key="drive",
        max_mb=10.0,
        access_location="Drive (< 10 MB)",
        description="Google Drive synced PDFs readable via Drive integration",
        gs_presets=("/ebook", "/screen"),
    ),
    "chat_visual": TargetProfile(
        key="chat_visual",
        max_mb=35.0,
        access_location="Chat — Visual/Images (< 35 MB)",
        description="Image-heavy PDFs & visual/page-image reading in chat (30–40 MB band)",
        gs_presets=("/printer", "/ebook", "/screen"),
    ),
    "chat_general": TargetProfile(
        key="chat_general",
        max_mb=100.0,
        access_location="Chat — General (< 100 MB)",
        description="General PDF reading directly uploaded into chat",
        gs_presets=("/printer", "/ebook", "/screen"),
    ),
}


def get_profile(key: str, max_mb_override: Optional[float] = None) -> TargetProfile:
    """Resolve a named profile with an optional custom MB ceiling override."""
    if key not in PROFILES:
        valid = ", ".join(sorted(PROFILES.keys()))
        raise ValueError(f"Unknown profile '{key}'. Valid profiles: {valid}")
    base = PROFILES[key]
    if max_mb_override is None:
        return base
    if max_mb_override <= 0:
        raise ValueError("max_mb_override must be > 0")
    return TargetProfile(
        key=base.key,
        max_mb=float(max_mb_override),
        access_location=f"{base.key} (< {max_mb_override:g} MB)",
        description=base.description,
        gs_presets=base.gs_presets,
    )


def classify_gemini_location(size_bytes: int) -> str:
    """Return the strictest Gemini access tier that a given file size satisfies."""
    mb = size_bytes / (1024 * 1024)
    if mb <= PROFILES["drive"].max_mb:
        return "Drive (< 10 MB) | Chat Visual | Chat General"
    if mb <= PROFILES["chat_visual"].max_mb:
        return "Chat — Visual/Images (< 35 MB) | Chat General"
    if mb <= PROFILES["chat_general"].max_mb:
        return "Chat — General (< 100 MB)"
    return "Exceeds 100 MB (Needs further split/compression)"
