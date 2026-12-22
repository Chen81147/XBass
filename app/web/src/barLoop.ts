// Bar-level loop selection helpers. The alphaTab playback range works in
// midi ticks, while the UI selects whole master bars. Keep the conversions
// and layout lookups in one place so playback and overlays agree.

export type BarLoopRange = {
  startBar: number;
  endBar: number;
};

export type LoopTicks = {
  startTick: number;
  endTick: number;
};

export type LoopSegment = {
  left: number;
  top: number;
  width: number;
  height: number;
};

const OVERLAY_CLASS = "xbass-loop-overlay";

export function normalizeBarRange(a: number, b: number): BarLoopRange {
  return a <= b
    ? { startBar: a, endBar: b }
    : { startBar: b, endBar: a };
}

export function sameBarRange(
  a: BarLoopRange | null,
  b: BarLoopRange | null,
): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return a.startBar === b.startBar && a.endBar === b.endBar;
}

// Returns the exact tick span for the selected bars. The end tick is the end
// of the last selected bar (not the start of its last beat), so the loop
// includes the final note and rest of that bar.
export function loopTicksForRange(
  score: any,
  range: BarLoopRange | null,
): LoopTicks | null {
  if (!score || !range) return null;
  const bars: any[] = score.masterBars ?? [];
  if (range.startBar < 0 || range.endBar >= bars.length) return null;
  const startBar = bars[range.startBar];
  const endBar = bars[range.endBar];
  const startTick = Number(startBar?.start);
  const endDuration = Number(endBar?.calculateDuration?.() ?? 0);
  const endTick = Number(endBar?.start) + endDuration;
  if (
    !Number.isFinite(startTick) ||
    !Number.isFinite(endTick) ||
    endTick <= startTick
  ) {
    return null;
  }
  return { startTick, endTick };
}

// Finds the master bar under a viewport point by using the rendered layout
// bounds. With `clamp` enabled (during a drag) the nearest bar wins even when
// the pointer is in the margin or between systems; on pointerdown clamping is
// disabled so padding around the score does not start a selection.
export function findBarIndexAtPoint(
  api: any,
  host: HTMLElement | null,
  clientX: number,
  clientY: number,
  options: { clamp?: boolean } = {},
): number | null {
  if (!host || !api) return null;
  const systems: any[] = api.boundsLookup?.staffSystems ?? [];
  if (!systems.length) return null;
  const hostRect = host.getBoundingClientRect();
  const x = clientX - hostRect.left;
  const y = clientY - hostRect.top;

  let system: any = null;
  let systemDistance = Infinity;
  for (const candidate of systems) {
    const bounds = candidate?.realBounds;
    if (!bounds || !candidate?.bars?.length) continue;
    const dy =
      y < bounds.y
        ? bounds.y - y
        : y > bounds.y + bounds.h
          ? y - (bounds.y + bounds.h)
          : 0;
    if (dy < systemDistance) {
      systemDistance = dy;
      system = candidate;
    }
  }
  if (!system) return null;

  const clamp = options.clamp === true;
  if (!clamp) {
    const bounds = system.realBounds;
    if (
      systemDistance > 0 ||
      x < bounds.x ||
      x > bounds.x + bounds.w
    ) {
      return null;
    }
  }

  let bar: any = null;
  let barDistance = Infinity;
  for (const candidate of system.bars) {
    const bounds = candidate?.realBounds;
    if (!bounds || typeof candidate.index !== "number") continue;
    const dx =
      x < bounds.x
        ? bounds.x - x
        : x > bounds.x + bounds.w
          ? x - (bounds.x + bounds.w)
          : 0;
    if (dx < barDistance) {
      barDistance = dx;
      bar = candidate;
    }
  }
  return bar ? (bar.index as number) : null;
}

// One highlight block per staff system that contains any selected bar. Bars
// are contiguous within a system, so a single rectangle covers the range and
// selections crossing a line break stay visually continuous.
export function loopRangeSegments(
  api: any,
  range: BarLoopRange | null,
): LoopSegment[] {
  if (!range || !api) return [];
  const segments: LoopSegment[] = [];
  for (const system of api.boundsLookup?.staffSystems ?? []) {
    let left = Infinity;
    let top = Infinity;
    let right = -Infinity;
    let bottom = -Infinity;
    let found = false;
    for (const bar of system?.bars ?? []) {
      if (bar.index < range.startBar || bar.index > range.endBar) continue;
      const bounds = bar.realBounds;
      if (!bounds) continue;
      found = true;
      left = Math.min(left, bounds.x);
      top = Math.min(top, bounds.y);
      right = Math.max(right, bounds.x + bounds.w);
      bottom = Math.max(bottom, bounds.y + bounds.h);
    }
    if (found && right > left && bottom > top) {
      segments.push({
        left,
        top,
        width: right - left,
        height: bottom - top,
      });
    }
  }
  return segments;
}

export function clearLoopOverlay(host: HTMLElement | null): void {
  if (!host) return;
  for (const element of host.querySelectorAll(`:scope > .${OVERLAY_CLASS}`)) {
    element.remove();
  }
}

// Keeps an imperative overlay inside the alphaTab host (next to the existing
// amber stem highlight) so its coordinates share the renderer's layout space
// and follow page scrolling for free.
export function renderLoopOverlay(
  host: HTMLElement | null,
  api: any,
  range: BarLoopRange | null,
): void {
  if (!host) return;
  const segments = loopRangeSegments(api, range);
  if (!range || !segments.length) {
    clearLoopOverlay(host);
    return;
  }

  let overlay = host.querySelector(
    `:scope > .${OVERLAY_CLASS}`,
  ) as HTMLElement | null;
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.className = OVERLAY_CLASS;
    overlay.setAttribute("aria-hidden", "true");
    host.appendChild(overlay);
  }
  overlay.dataset.startBar = String(range.startBar);
  overlay.dataset.endBar = String(range.endBar);
  overlay.replaceChildren();
  for (const segment of segments) {
    const block = document.createElement("div");
    block.className = "xbass-loop-block";
    block.style.left = `${Math.max(0, segment.left)}px`;
    block.style.top = `${Math.max(0, segment.top)}px`;
    block.style.width = `${segment.width}px`;
    block.style.height = `${segment.height}px`;
    overlay.appendChild(block);
  }
}
