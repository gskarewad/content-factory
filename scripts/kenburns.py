"""Frame-accurate planning and FFmpeg filters for animated stills."""


def plan_clips(boundaries_frames: list[int], total_frames: int, overlap_frames: int) -> list[dict]:
    if len(boundaries_frames) < 2 or boundaries_frames[0] != 0 or boundaries_frames[-1] != total_frames:
        raise ValueError("Boundaries must begin at zero and end at total_frames")
    if overlap_frames < 0 or overlap_frames % 2:
        raise ValueError("Overlap must be a nonnegative even number of frames")
    half = overlap_frames // 2
    clips = []
    for index, (start, end) in enumerate(zip(boundaries_frames, boundaries_frames[1:])):
        if end - start <= overlap_frames:
            raise ValueError("Scene is too short for the requested transition")
        left = half if index else 0
        right = half if index < len(boundaries_frames) - 2 else 0
        clips.append({"index": index, "start": start - left, "end": end + right,
                      "frames": end - start + left + right})
    return clips


def merge_offsets(lengths: list[int], overlap: int, fps: float) -> tuple[list[float], int]:
    if not lengths or fps <= 0 or overlap < 0 or any(length <= overlap for length in lengths):
        raise ValueError("Clip lengths and FPS must be positive and exceed the overlap")
    total = lengths[0]
    offsets = []
    for length in lengths[1:]:
        offsets.append((total - overlap) / fps)
        total += length - overlap
    return offsets, total


def group_batches(items: list, size: int) -> list[list]:
    if size < 2:
        raise ValueError("Batch size must be at least two")
    return [items[index:index + size] for index in range(0, len(items), size)]


def motion_for(index: int) -> str:
    return ("zoom_in", "pan_right", "zoom_out", "pan_left")[index % 4]


def build_zoompan_filter(width: int, height: int, frames: int, fps: int,
                         motion: str, zmax: float, cfg: dict) -> str:
    if min(width, height, fps) <= 0 or frames < 2 or zmax < 1:
        raise ValueError("Invalid image dimensions, frame count, FPS or zoom")
    upscale = cfg["upscale_factor"]
    progress = f"(on/{frames - 1})"
    if cfg["zoom"]["easing"] == "smooth":
        progress = f"({progress}*{progress}*(3-2*{progress}))"
    elif cfg["zoom"]["easing"] != "linear":
        raise ValueError("Unsupported zoom easing")
    if motion in ("zoom_in", "zoom_out"):
        zoom = (f"1+({zmax}-1)*{progress}" if motion == "zoom_in"
                else f"{zmax}-({zmax}-1)*{progress}")
        x = "iw/2-iw/zoom/2"
    elif motion in ("pan_right", "pan_left"):
        zoom = str(cfg["zoom"]["pan_zoom"])
        x = f"(iw-iw/zoom)*{progress if motion == 'pan_right' else f'(1-{progress})'}"
    else:
        raise ValueError(f"Unknown motion: {motion}")
    return (
        f"scale={width * upscale}:{height * upscale}:flags=lanczos:"
        f"force_original_aspect_ratio=increase,crop={width * upscale}:{height * upscale},"
        f"zoompan=z='{zoom}':x='{x}':y='ih/2-ih/zoom/2':d={frames}:s={width}x{height}:fps={fps},"
        "setsar=1,format=yuv420p"
    )


def build_xfade_filter(n: int, offsets: list[float], overlap_s: float) -> str:
    if n < 2 or len(offsets) != n - 1 or overlap_s <= 0:
        raise ValueError("Invalid xfade inputs")
    filters = []
    for index, offset in enumerate(offsets):
        previous = "[0:v]" if index == 0 else f"[v{index}]"
        filters.append(f"{previous}[{index + 1}:v]xfade=transition=fade:"
                       f"duration={overlap_s:.9f}:offset={offset:.9f}[v{index + 1}]")
    return ";".join(filters)
